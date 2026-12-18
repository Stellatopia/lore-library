"""Private network for explicitly approved venue facts. Originals stay in the library."""

import asyncio
import json
import re
from dataclasses import asdict, dataclass
from uuid import UUID

import psycopg
from current_evidence import active, dated
from publication import Authority, Federation, Proposal
from venue_lookup import Locator, compare_served


@dataclass(frozen=True)
class Whole:
    library: str
    knowledge_revision: int
    corpus_revision: int


def snapshot(lib, lid):
    live = lib.call(f"/v1/libraries/{lid}/wiki/lifecycle").json()
    return Whole(lid, live["knowledge_revision"], live["corpus_revision"])


def decode(raw):
    value = json.loads(raw)
    return Whole(**value) if "corpus_revision" in value else Locator(**value)


def shared(lib, s, term, requested):
    from query import query

    if not term.strip():
        raise ValueError("a keyword is required")
    view = s.view(requested)
    hits = []
    read = dated(lib.read)
    for lid in view.members:
        grant = s.approved_locator(view, lid)
        if not isinstance(grant, Whole) or grant != snapshot(lib, lid):
            raise PermissionError("snapshot changed")
        hit = lib.checked(
            lid, query(read, lid, term, lambda line: term.strip().casefold() in line.casefold())
        )
        ref = hit["reference"]
        if not ref:
            continue
        if not view.allows(lid) or not active(lib.read, lid, ref) or lib.resolve(lid, ref) != hit["text"]:
            raise PermissionError("source changed")
        hits.append(hit)
    if view.snapshot() != view.members:
        raise PermissionError("membership changed")
    return {"revision": view.version, "hits": hits}


def service(lib, records):
    dsn = json.loads((lib.opts.home.parent / "network.json").read_text())["dsn"]

    def revision(lid):
        if lid not in records:
            return 0
        bound = records[lid][1]
        if isinstance(bound, Whole):
            return 1 if snapshot(lib, lid) == bound else 0
        if not active(lib.read, lid, bound.reference()):
            return 0
        data = lib.call(f"/v1/libraries/{lid}/wiki/lifecycle").json()
        # Changing the source collection also invalidates approval, even with no wiki edit.
        a, b = data["knowledge_revision"], data["corpus_revision"]
        return (a + b) * (a + b + 1) // 2 + b

    def authority():
        return Authority("owner", frozenset(records), frozenset(records))

    network = Federation(dsn, "venue", "exhibitions", authority, lambda: records, revision)
    with psycopg.connect(dsn, autocommit=True) as pg:
        pg.execute("CREATE SCHEMA IF NOT EXISTS venue")
        if not pg.execute("SELECT to_regclass('venue.networks')").fetchone()[0]:
            network.initialize()
    return network


def locate(lib, lid, sid, line):
    offset = 0
    while offset is not None:
        data = lib.read(f"/v1/libraries/{lid}/sources?offset={offset}")
        for meta in data["items"]:
            if meta["id"] == sid and meta.get("library_id") == lid:
                loc = Locator.from_source(meta, line)
                value = lib.resolve(lid, loc.reference())
                if value and re.fullmatch(
                    r"[A-Z][a-zA-Z0-9]+ (的场地编号是 [A-Z][a-zA-Z0-9]+|所在园区是 .+?)。", value
                ):
                    return loc, value
                raise ValueError("expected one verified exhibition or park relation")
        offset = data["next_offset"]
    raise ValueError("unknown source")


def network(lib, params):
    db = lib.db
    db.execute("CREATE TABLE IF NOT EXISTS publications(lid TEXT PRIMARY KEY, locator TEXT, proposal TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS pending_publications(lid TEXT PRIMARY KEY, locator TEXT, proposal TEXT)"
    )
    records = {}
    proposals = {}
    for lid, locator, proposal in db.execute("SELECT * FROM publications"):
        records[lid] = (lid, decode(locator))
        proposals[lid] = Proposal(**json.loads(proposal))
    s = service(lib, records)
    match params:
        case ["propose", name, *params]:
            lid = lib.library(name)
            if params == ["all"]:
                loc = snapshot(lib, lid)
                preview = {"scope": "whole-library", "snapshot": asdict(loc)}
            elif len(params) == 2:
                loc, text = locate(lib, lid, str(UUID(params[0])), int(params[1]))
                preview = {"reference": loc.reference(), "text": text}
            else:
                raise ValueError("specify all or SOURCE_UUID LINE")

            records[lid] = (lid, loc)
            proposal = s.propose(lid)
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO pending_publications VALUES (?,?,?)",
                    (lid, json.dumps(asdict(loc)), json.dumps(asdict(proposal))),
                )
            return asdict(proposal) | preview
        case ["approve", name, digest]:
            lid = lib.library(name)
            pending = db.execute(
                "SELECT locator,proposal FROM pending_publications WHERE lid=?", (lid,)
            ).fetchone()
            if pending:
                records[lid] = (lid, decode(pending[0]))
                proposals[lid] = Proposal(**json.loads(pending[1]))
            p = proposals.get(lid)
            if not p or p.digest != digest:
                raise ValueError("missing or mismatched proposal")
            loc = records[lid][1]
            if not isinstance(loc, Whole) and not lib.resolve(lid, loc.reference()):
                raise ValueError("source no longer available")
            version = s.approve(p)
            if pending:
                # Keep the pending row until the service commits. A repeated approval
                # after an interrupted local update uses the same service digest.
                with db:
                    db.execute("INSERT OR REPLACE INTO publications VALUES (?,?,?)", (lid, *pending))
                    db.execute("DELETE FROM pending_publications WHERE lid=?", (lid,))
            return {"revision": version}
        case ["remove", name]:
            lid = lib.library(name)
            # Withdrawing a pending-only member is allowed, but never publishes it.
            pending = db.execute("SELECT locator FROM pending_publications WHERE lid=?", (lid,)).fetchone()
            if pending and lid not in records:
                records[lid] = (lid, decode(pending[0]))
            version = s.remove(lid)
            with db:
                db.execute("DELETE FROM publications WHERE lid=?", (lid,))
                db.execute("DELETE FROM pending_publications WHERE lid=?", (lid,))
            return {"revision": version}
        case ["show"]:
            view = s.view()
            return {"revision": view.version, "members": view.members}
        case ["search", term, *names]:
            selection = {lid for lid, (_, entry) in records.items() if isinstance(entry, Whole)}
            if names:
                selection.intersection_update(lib.library(name) for name in names)
            return shared(lib, s, term, selection)
        case ["ask", question, *names]:
            selection = {lid for lid, (_, entry) in records.items() if isinstance(entry, Locator)}
            if names:
                selection.intersection_update(lib.library(name) for name in names)
            return asyncio.run(compare_served(s, question, dated(lib.read), selection))
        case _:
            raise ValueError(
                "network propose LIB all | propose LIB SID LINE | approve LIB DIGEST | search TERM [LIB ...] "
                "| remove LIB | show | ask QUESTION [LIB ...]"
            )
