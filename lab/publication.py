"""Trusted application service for whole-library publication in the network lab."""

import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256

import psycopg
from psycopg import sql


@dataclass(frozen=True)
class Authority:
    """Resolved by the host for this authenticated session and network."""

    role: str
    readable: frozenset[str]
    shareable: frozenset[str]


@dataclass(frozen=True)
class Proposal:
    network: str
    library: str
    generation: int
    digest: str


@dataclass(frozen=True)
class View:
    network: "Federation"
    version: int
    members: tuple[str, ...]

    def snapshot(self):
        current = self.network.view(self.members)
        return current.members if current.version == self.version else ()

    def allows(self, library):
        return library in self.snapshot()


class Federation:
    """One host-bound network and subject. Never take grants from the request.

    The host supplies the complete live originals and a monotonic publication
    revision including wiki and relationship edits. Only hashes are persisted.
    """

    def __init__(self, dsn, schema, network, authority, live, revision):
        self._dsn = dsn
        self._schema = schema
        self._network = network
        self._authority = authority
        self._live = live
        self._revision = revision

    @contextmanager
    def _db(self):
        with psycopg.connect(self._dsn, connect_timeout=5) as db:
            db.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(self._schema)))
            db.execute("SET LOCAL lock_timeout TO '3s'")
            yield db

    def _manager(self):
        grants = self._authority()
        if grants.role not in ("owner", "admin"):
            raise PermissionError("manager required")
        return grants

    def initialize(self):
        """Provision only the dedicated lab schema, outside the product database."""
        self._manager()
        with self._db() as db:
            db.execute("CREATE TABLE networks (name text PRIMARY KEY, revision bigint NOT NULL)")
            db.execute(
                "CREATE TABLE publications (network text REFERENCES networks(name), library text, "
                "generation bigint NOT NULL, digest text, PRIMARY KEY(network, library))"
            )

    def _digest(self, name):
        return self._digest_for(name, self._live().get(name))

    def _digest_for(self, name, originals):
        rev = self._revision(name)
        if not originals or type(rev) is not int or rev <= 0:
            return None
        rows = []
        for label, source in originals if isinstance(originals, list) else [originals]:
            if name != source.library or not label:
                return None
            rows.append([label, asdict(source)])
        raw = json.dumps([rev, rows], sort_keys=True, separators=(",", ":")).encode()
        return sha256(raw).hexdigest()

    def _entry(self, db, library):
        row = db.execute(
            "SELECT generation, digest FROM publications WHERE network=%s AND library=%s",
            (self._network, library),
        ).fetchone()
        return row or (0, None)

    def propose(self, name):
        grants = self._manager()
        if name not in grants.shareable or name not in grants.readable:
            raise PermissionError("not shareable")
        with self._db() as db:
            generation, _ = self._entry(db, name)
        digest = self._digest(name)
        if not digest:
            raise PermissionError("unavailable")
        return Proposal(self._network, name, generation, digest)

    def approve(self, proposal):
        if proposal.network != self._network or not proposal.digest:
            raise PermissionError("wrong network or empty proposal")
        return self._change(proposal.library, proposal)

    def remove(self, name):
        return self._change(name, None)

    def _change(self, name, proposal):
        self._manager()
        net = self._network
        with self._db() as db:
            db.execute("INSERT INTO networks VALUES (%s,0) ON CONFLICT DO NOTHING", (net,))
            (version,) = db.execute(
                "SELECT revision FROM networks WHERE name=%s FOR UPDATE", (net,)
            ).fetchone()
            grants = self._manager()
            generation, old = self._entry(db, name)
            digest = None
            if proposal is not None:
                if name not in grants.shareable or name not in grants.readable:
                    raise PermissionError("not shareable")
                digest = self._digest(name)
                if digest != proposal.digest or (generation != proposal.generation and old != digest):
                    raise PermissionError("expired proposal")
            if digest == old:
                return version
            db.execute(
                "INSERT INTO publications VALUES (%s,%s,%s,%s) ON CONFLICT(network, library) "
                "DO UPDATE SET generation=excluded.generation, digest=excluded.digest",
                (net, name, generation + 1, digest),
            )
            db.execute("UPDATE networks SET revision=revision+1 WHERE name=%s", (net,))
            return version + 1

    def view(self, requested=None):
        grants = self._authority()
        names = grants.readable if requested is None else grants.readable.intersection(requested)
        with self._db() as db:
            rows = db.execute(
                "SELECT n.revision,p.library,p.digest FROM networks n LEFT JOIN publications p "
                "ON n.name=p.network AND p.digest IS NOT NULL AND p.library=ANY(%s) "
                "WHERE n.name=%s ORDER BY p.library",
                (list(names), self._network),
            ).fetchall()
        approved = tuple(
            name for _, name, digest in rows if name is not None and self._digest(name) == digest
        )
        return View(self, rows[0][0] if rows else 0, approved)

    def approved_locator(self, scope, name):
        if scope.network is not self or not scope.allows(name):
            return None
        entry = self._live().get(name)
        if not isinstance(entry, tuple) or len(entry) != 2 or not scope.allows(name):
            return None
        with self._db() as db:
            _, digest = self._entry(db, name)
        if not digest or self._digest_for(name, entry) != digest or not scope.allows(name):
            return None
        return entry[1]

    async def query(self, question, graph, snapshot, requested=None):
        """Use the existing search, rechecking authority after async graph access."""
        from network import compare

        pinned = self.view(requested)
        answer = await compare(question, graph, snapshot, pinned, self._live())
        if pinned.snapshot() != pinned.members:
            return {"keywords": [], "path": [], "sources": []}
        return answer
