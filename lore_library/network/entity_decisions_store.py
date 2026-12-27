"""Network-local decisions for concrete #524 occurrences. Never persist the raw contexts."""

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from operator import itemgetter
from uuid import UUID

from psycopg.types.json import Jsonb

from lore_library.clock import today
from lore_library.config import connect_database
from lore_library.network.entity_decision import _side, _verdict, _verified
from lore_library.network.entity_mentions import library_mentions
from lore_library.network.rebuild import network_uuid
from lore_library.network.service import MAPPING_COLUMNS, NetworkError, _mapping

# The registered 0012 has neither alias column. Keep its ordinary verdicts readable.
FIELDS = (
    "decision, source, left_alias, right_alias, left_meaning, right_meaning, "
    "COALESCE((to_jsonb(network_entity_decision)->>'searchable')::boolean, false), "
    "(to_jsonb(network_entity_decision)->>'alias_revision')::bigint"
)
AFFECTED = """network_id = %(network)s AND (
    (left_library = %(library)s AND left_source = %(source)s AND left_ref->>'version' = %(version)s)
 OR (right_library = %(library)s AND right_source = %(source)s AND right_ref->>'version' = %(version)s))"""


def _ref(hit):
    fields = (
        "library_id",
        "source_id",
        "path",
        "version",
        "content_sha256",
        "name",
        "line",
        "column",
        "end_column",
    )
    return {k: hit[k] for k in fields}


def mention_key(hit):
    return sha256(json.dumps([hit["network_id"], _ref(hit)], sort_keys=True).encode()).hexdigest()


def confirmed_ids(neighbors):
    """Only fully confirmed groups share a key. A-B and B-C cannot bypass a missing or different A-C."""
    return {
        key: min(group) if all(neighbors[other] == group for other in group) else key
        for key, group in neighbors.items()
    }


def _state(network, key, *fields):
    return sha256(json.dumps([network, key, *fields], ensure_ascii=False).encode()).hexdigest()


def review_state(result):
    """The form version of one stored review row for its network and canonical pair."""
    first, second = result["left"], result["right"]
    left, right = first["mention"], second["mention"]
    key, _, reverse = _pair(left, right)
    if reverse:
        first, second = second, first
    return _state(
        str(network_uuid(left["network_id"])),
        key.hex(),
        result["decision"],
        result["source"],
        first["alias"],
        second["alias"],
        first["meaning"],
        second["meaning"],
        result["searchable"],
        result["alias_revision"],
        first["admission"],
        second["admission"],
    )


def pair_key(left, right):
    """The opaque form identity of one ordered pair of mentions."""
    return _pair(left, right)[0].hex()


def _alias(value):
    return isinstance(value, str) and value.strip() and value.isprintable()


def _pair(left, right):
    # Keep long paths out of the B-tree. Direction and display text are not identity.
    refs = [_ref(left), _ref(right)]
    position = itemgetter("library_id", "source_id", "line", "column", "end_column")
    reverse = position(left) > position(right)
    if reverse:
        refs.reverse()
    key = sha256(json.dumps(refs, sort_keys=True).encode()).digest()
    return key, refs, reverse


def _result(snapshot, row, left, right, reverse=False):
    if row is None:
        return None
    decision, source, a, b, first, second, searchable, revision = row
    if reverse:
        a, b, first, second = b, a, second, first
    return {
        "decision": decision,
        "source": source,
        "may_link": decision == "same",
        "searchable": searchable,
        "alias_revision": revision,
        "left": {
            "mention": left,
            "alias": a,
            "meaning": first,
            "admission": snapshot.admissions[left["library_id"], left["source_id"]],
        },
        "right": {
            "mention": right,
            "alias": b,
            "meaning": second,
            "admission": snapshot.admissions[right["library_id"], right["source_id"]],
        },
    }


@dataclass
class _Snapshot:
    network: UUID
    day: date
    heads: dict[str, str]
    admissions: dict[tuple[str, str], str] = field(default_factory=dict)


@contextmanager
def _snapshot(index, network):
    """PG locks protect approvals, but each file library can change independently."""
    with connect_database(index.conninfo) as conn:
        snapshot = _Snapshot(network, today(), {})
        yield conn, snapshot
        # Check all first-seen heads after the last read, still inside the transaction.
        # A mismatch here also rolls back a registration that waited on a conflicting row.
        for library_id, head in snapshot.heads.items():
            library = index.libraries.get(library_id)
            if library is None or library.git.head() != head:
                raise NetworkError("version-changed", library_id)
        if today() != snapshot.day:
            raise NetworkError("version-changed", "source validity day changed")


def _approved_source(index, conn, snapshot, ref):
    """Lock the current source mapping and pin its library revision for the whole operation."""
    library_id = ref["library_id"]
    row = conn.execute(
        f"SELECT {MAPPING_COLUMNS}, xmin::text FROM public.network_source "
        "WHERE network_id=%s AND library_id=%s AND source_id=%s AND status='approved' FOR SHARE",
        (snapshot.network, library_id, ref["source_id"]),
    ).fetchone()
    if not row:
        return None
    mapping = _mapping(row)
    library = index.libraries.get(library_id)
    if library is None:
        return None
    if library_id not in snapshot.heads:
        snapshot.heads[library_id] = library.git.head()
    revision = library.revision()
    if library.source_versions().get(mapping["path"]) != mapping["version"]:
        return None
    # source_versions can report the first addition when a path was deleted and added again.
    # The approved version must identify the latest addition, even for byte-identical originals.
    additions = library.git.run("log", "-2", "--diff-filter=A", "--format=%H", "--", mapping["path"]).split()
    if not additions or (
        len(additions) > 1 and library.history()[-mapping["version"]]["commit"] != additions[0]
    ):
        return None
    # Identify the locked admission itself. Transaction start time alone cannot order re-selection.
    stamp = (snapshot.network.hex, library_id, ref["source_id"], mapping["recorded_at"], row[-1])
    snapshot.admissions[library_id, ref["source_id"]] = sha256(json.dumps(stamp).encode()).hexdigest()
    return library, mapping, revision


def _hits(index, conn, snapshot, ref):
    """Lock only this admission and use the build's own raw checks and location rules."""
    library_id = ref.get("library_id")
    name = ref.get("name")
    if not all(
        isinstance(v, str) and v.strip() and "\0" not in v for v in (library_id, ref.get("source_id"), name)
    ):
        return []
    if len(name) > 200 or "\n" in name:
        return []
    approved = _approved_source(index, conn, snapshot, ref)
    if not approved:
        return []
    library, mapping, revision = approved
    day = snapshot.day
    items = []
    paths, _, _ = index._collect_library(library, library_id, [mapping], items, [], as_of=day)
    if library.revision() != revision:
        raise NetworkError("version-changed", library_id)
    raw = {item.path: item.text for item in items if item.kind == "raw"}
    return library_mentions(name, paths, raw, {}, revision, day)[0]


def _check(index, conn, snapshot, left, right):
    if not isinstance(left, dict) or not isinstance(right, dict) or left == right:
        return False
    hits = _hits(index, conn, snapshot, left)
    if not _verified(left, hits):
        return False
    if any(left[k] != right.get(k) for k in ("library_id", "source_id", "name")):
        hits = _hits(index, conn, snapshot, right)
    return _verified(right, hits) is not None


def _decision(result, sides):
    decision, source = result.get("decision"), result.get("source")
    if source == "user" and decision in ("same", "different"):
        return decision, source, [None, None]
    # Pending is not a verdict, but each display explanation still needs its own located quote.
    verified = []
    for side in sides:
        evidence = {k: side.get(k) for k in ("meaning", "label", "quote")}
        verified.append(_side(side["mention"], evidence))
    meanings = [item["meaning"] if item else None for item in verified]
    if source in (None, "model") and decision == "pending":
        return decision, "model", meanings
    if source == "model" and decision in ("same", "different") and "anchor" in result:
        if _verdict(result, *verified) == decision:
            return decision, source, meanings
    raise NetworkError("invalid-input", "explicit user or verified model decision required")


def _read(conn, snapshot, key, left, right, reverse):
    row = conn.execute(
        f"SELECT {FIELDS} FROM public.network_entity_decision WHERE network_id=%s AND pair_key=%s",
        (snapshot.network, key),
    ).fetchone()
    return _result(snapshot, row, left, right, reverse)


class EntityDecisionStore:
    def __init__(self, index):
        self.index = index

    def get(self, network_id, left, right):
        network = network_uuid(network_id)
        with _snapshot(self.index, network) as (conn, snapshot):
            if not _check(self.index, conn, snapshot, left, right):
                return None
            key, _, reverse = _pair(left, right)
            return _read(conn, snapshot, key, left, right, reverse)

    def register(self, network_id, result):
        """Accept a #525 result or an explicit user verdict. A retry cannot replace a user verdict."""
        network = network_uuid(network_id)
        if not isinstance(result, dict):
            raise NetworkError("invalid-input", "decision required")
        sides = [result.get(k) for k in ("left", "right")]
        if not all(isinstance(s, dict) for s in sides):
            raise NetworkError("invalid-input", "two located mentions required")
        left, right = [s.get("mention") for s in sides]
        with _snapshot(self.index, network) as (conn, snapshot):
            if not _check(self.index, conn, snapshot, left, right):
                raise NetworkError("invalid-input", "two distinct current mentions required")
            decision, source, meanings = _decision(result, sides)
            key, refs, reverse = _pair(left, right)
            aliases = [s.get("alias", s["mention"]["name"]) for s in sides]
            if not all(_alias(a) for a in aliases):
                raise NetworkError("invalid-input", "invalid alias")
            if reverse:
                aliases.reverse()
                meanings.reverse()
            # An upsert has no prior row to inspect. Only reference columns present in this plan.
            upgraded = conn.execute(
                "SELECT count(*) = 2 FROM pg_attribute "
                "WHERE attrelid='public.network_entity_decision'::regclass AND NOT attisdropped "
                "AND attname IN ('searchable', 'alias_revision')"
            ).fetchone()[0]
            alias_update = (
                "searchable=d.searchable AND excluded.decision='same' AND excluded.source='user', "
                "alias_revision=d.alias_revision+1,"
                if upgraded
                else ""
            )
            conn.execute(
                f"""INSERT INTO public.network_entity_decision AS d
                   (network_id, pair_key, left_ref, right_ref, left_alias, right_alias,
                    left_meaning, right_meaning, decision, source)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (network_id, pair_key) DO UPDATE SET
                     decision=excluded.decision, source=excluded.source,
                     {alias_update}
                     left_alias=excluded.left_alias, right_alias=excluded.right_alias,
                     left_meaning=CASE WHEN excluded.source='user' THEN d.left_meaning
                                       ELSE excluded.left_meaning END,
                     right_meaning=CASE WHEN excluded.source='user' THEN d.right_meaning
                                        ELSE excluded.right_meaning END
                   WHERE d.source <> 'user' OR excluded.source = 'user'""",
                (network, key, Jsonb(refs[0]), Jsonb(refs[1]), *aliases, *meanings, decision, source),
            )
            return _read(conn, snapshot, key, left, right, reverse)

    def act(self, network_id, key, action, *, expected, left_alias=None, right_alias=None):
        """Apply one review action to a stored pair of this network.

        The caller names the pair and the review state its form showed. Both originals are
        revalidated against current approved admissions, and the row is locked and compared
        before writing. ``same`` and ``different`` store a user verdict; ``aliases`` changes
        display text only; ``withdraw`` returns the pair to pending. Saving and forgetting
        a searchable pair are explicit actions on the two original names.
        """
        network = network_uuid(network_id)
        if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise NetworkError("invalid-input", "entity pair required")
        if action not in ("same", "different", "aliases", "withdraw", "save_alias", "forget_alias"):
            raise NetworkError("invalid-input", "invalid review action")
        pair = bytes.fromhex(key)
        select = (
            f"SELECT left_ref, right_ref, {FIELDS} FROM public.network_entity_decision "
            "WHERE network_id=%s AND pair_key=%s"
        )
        with _snapshot(self.index, network) as (conn, snapshot):
            row = conn.execute(select, (network, pair)).fetchone()
            if row is None:
                raise NetworkError("invalid-input", "entity pair not found in this network")
            left_ref, right_ref, *stored = row
            hits = []
            for ref in (left_ref, right_ref):
                hit = next(
                    (one for one in _hits(self.index, conn, snapshot, ref) if _ref(one) == ref),
                    None,
                )
                if hit is None:
                    raise NetworkError("invalid-input", "two distinct current mentions required")
                hits.append(hit)
            # Lock after the source admissions, in the same order as retry registration.
            locked = conn.execute(select + " FOR UPDATE", (network, pair)).fetchone()
            current = _result(snapshot, stored, *hits)
            if locked != row or pair_key(*hits) != key or expected != review_state(current):
                raise NetworkError("version-changed", "entity pair changed; reload the page")
            decision, source = locked[2], locked[3]
            revision = ", alias_revision=alias_revision+1" if locked[9] is not None else ""
            if action in ("save_alias", "forget_alias"):
                if (decision, source) != ("same", "user"):
                    raise NetworkError("invalid-input", "confirmed same entity required")
                if not revision:
                    raise NetworkError("invalid-input", "network alias migration required")
                saved = action == "save_alias"
                if saved != locked[8]:
                    conn.execute(
                        "UPDATE public.network_entity_decision "
                        "SET searchable=%s, alias_revision=alias_revision+1 "
                        "WHERE network_id=%s AND pair_key=%s",
                        (saved, network, pair),
                    )
            elif action == "aliases":
                if not all(_alias(a) for a in (left_alias, right_alias)):
                    raise NetworkError("invalid-input", "invalid alias")
                conn.execute(
                    f"UPDATE public.network_entity_decision SET left_alias=%s, right_alias=%s{revision} "
                    "WHERE network_id=%s AND pair_key=%s",
                    (left_alias, right_alias, network, pair),
                )
            else:
                if action == "withdraw" and (decision, source) == ("pending", "user"):
                    raise NetworkError("invalid-input", "no verdict to withdraw")
                verdict = "pending" if action == "withdraw" else action
                if (decision, source) == (verdict, "user"):
                    return current
                clear = ", searchable=false" if revision else ""
                conn.execute(
                    f"UPDATE public.network_entity_decision SET decision=%s, source='user'{clear}{revision} "
                    "WHERE network_id=%s AND pair_key=%s",
                    (verdict, network, pair),
                )
            return _read(conn, snapshot, pair, hits[0], hits[1], False)

    def withdraw(self, network_id, left, right):
        """Return an existing decision to pending on the user's behalf.

        The row keeps user provenance, so neither the retry entry nor a later model
        registration can restore the withdrawn verdict; only another user decision can.
        A pair that was never decided has nothing to withdraw.
        """
        network = network_uuid(network_id)
        with _snapshot(self.index, network) as (conn, snapshot):
            if not _check(self.index, conn, snapshot, left, right):
                raise NetworkError("invalid-input", "two distinct current mentions required")
            key, _, reverse = _pair(left, right)
            current = _read(conn, snapshot, key, left, right, reverse)
            if not current:
                return None
            clear = (
                ", searchable=false, alias_revision=alias_revision+1"
                if current["alias_revision"] is not None
                else ""
            )
            changed = conn.execute(
                "UPDATE public.network_entity_decision "
                f"SET decision='pending', source='user'{clear} "
                "WHERE network_id = %s AND pair_key = %s AND (decision, source) <> ('pending', 'user')",
                (network, key),
            ).rowcount
            return _read(conn, snapshot, key, left, right, reverse) if changed else None

    def affected(self, network_id, library_id, source_id, version):
        """Read only pairs involving this source version. Reconstruct both sides from current originals."""
        network = network_uuid(network_id)
        params = dict(network=network, library=library_id, source=source_id, version=str(version))
        with _snapshot(self.index, network) as (conn, snapshot):
            rows = conn.execute(
                f"SELECT left_ref, right_ref, {FIELDS} FROM public.network_entity_decision WHERE {AFFECTED}",
                params,
            ).fetchall()
            return self._current_pairs(conn, snapshot, rows)

    def lookup_alias(self, network_id, name):
        """Return exact, current pairs separately. Equal spellings never join unrelated pairs."""
        if not _alias(name) or len(name) > 200:
            raise NetworkError("invalid-input", "invalid entity name")
        network = str(network_uuid(network_id))
        active = [item["library_id"] for item in self.index.network.list_libraries(network)]
        pairs = self.review(network, active) or []
        neighbors = {}
        matches = []
        for pair in pairs:
            if not pair["may_link"]:
                continue
            left, right = pair["left"]["mention"], pair["right"]["mention"]
            a, b = mention_key(left), mention_key(right)
            neighbors.setdefault(a, {a}).add(b)
            neighbors.setdefault(b, {b}).add(a)
            if (
                pair["searchable"]
                and pair["source"] == "user"
                and name.casefold() in (left["name"].casefold(), right["name"].casefold())
            ):
                matches.append((a, b, pair))
        ids = confirmed_ids(neighbors)
        return [pair for a, b, pair in matches if ids[a] == ids[b]]

    def review(self, network_id, active_libraries):
        """Read current pairs for this network only, without requiring a graph or a rebuild."""
        network = network_uuid(network_id)
        with _snapshot(self.index, network) as (conn, snapshot):
            # #526 is still staged. The ordinary management page also serves pre-0012 databases.
            available = conn.execute(
                "SELECT has_table_privilege(to_regclass('public.network_entity_decision'), 'SELECT')"
            ).fetchone()[0]
            if not available:
                return None
            rows = conn.execute(
                f"SELECT left_ref, right_ref, {FIELDS} FROM public.network_entity_decision "
                "WHERE network_id=%s AND left_library=ANY(%s) AND right_library=ANY(%s) ORDER BY pair_key",
                (network, active_libraries, active_libraries),
            ).fetchall()
            return self._current_pairs(conn, snapshot, rows)

    def _current_pairs(self, conn, snapshot, rows):
        results = []
        cache = {}
        for left, right, *row in rows:
            pair = []
            for ref in (left, right):
                key = ref["library_id"], ref["source_id"], ref["name"]
                if key not in cache:
                    cache[key] = _hits(self.index, conn, snapshot, ref)
                pair.append(next((hit for hit in cache[key] if _ref(hit) == ref), None))
            if all(pair):
                results.append(_result(snapshot, row, *pair))
        return results

    def invalidate(self, network_id, library_id, source_id, version):
        """A delayed removal must not erase a decision made on newer evidence."""
        params = dict(
            network=network_uuid(network_id), library=library_id, source=source_id, version=str(version)
        )
        with connect_database(self.index.conninfo) as conn:
            return conn.execute(
                f"DELETE FROM public.network_entity_decision WHERE {AFFECTED}", params
            ).rowcount
