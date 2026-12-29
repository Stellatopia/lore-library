"""Optional, request-owner scoped save commands for completed query confirmations."""

import time
from dataclasses import asdict
from secrets import token_urlsafe

from psycopg import Error as DatabaseError

from lore_library.files_decisions import save_library_alias, single_alias_token
from lore_library.files_mentions import SourceRef, library_mentions
from lore_library.library_git import LibraryError
from lore_library.network.entity_decisions_store import pair_key, review_state
from lore_library.network.query_confirmation import PendingPairs
from lore_library.network.service import NetworkError


class AliasSaves(PendingPairs):
    """One trusted owner per instance. Never accept a response body as a save command.

    The caller supplies live authorization and source approvals, and receives offers
    separately from the answer. Network targets are explicitly configured stores.
    """

    def __init__(self, libraries, *, approved, authorize, offer, networks=None):
        super().__init__()
        self.libraries = libraries
        self.approved = approved
        self.authorize = authorize
        self.offer = offer
        self.networks = networks or {}
        self._offers = {}

    def _completed(self, answer):
        if answer["grounding_status"] != "grounded":
            return
        for group in answer.get("confirmations") or [answer["confirmation"]]:
            if group["status"] != "same" or group.get("origin") != "query-user":
                continue
            sides = tuple(self._position(group[key]) for key in ("left", "right"))
            ids = tuple(side["source"].library_id for side in sides)
            names = tuple(side["name"] for side in sides)
            if ids[0] == ids[1] or names[0] == names[1]:
                continue
            targets = {}
            for index, key in enumerate(ids):
                if self.authorize(key, names) is True:
                    library = self.libraries.get(key)
                    if library is not None and library.wiki_id == key:
                        targets[key] = (names[1 - index], library.revision(), sides[index])
            for key, store in self.networks.items():
                if key in ids or self.authorize(key, names) is not True:
                    continue
                if group.get("network_id", key) != key:
                    continue
                try:
                    hits = [self._locate(side) for side in sides]
                    if not all(hits):
                        continue
                    refs = []
                    for hit in hits:
                        data = asdict(hit)
                        source = data.pop("source")
                        refs.append(
                            dict(
                                source,
                                network_id=key,
                                **{
                                    k: data[k]
                                    for k in (
                                        "name",
                                        "line",
                                        "column",
                                        "end_column",
                                        "context",
                                        "context_offset",
                                    )
                                },
                            )
                        )
                    row = store.get(key, *refs)
                    if row and row["decision"] == "same" and row["source"] == "user":
                        targets[key] = (names, review_state(row), pair_key(*refs))
                except (LibraryError, NetworkError, DatabaseError, ValueError, OSError):
                    continue
            if targets:
                ref = token_urlsafe(32)
                with self._lock:
                    if len(self._offers) >= self.limit:
                        del self._offers[next(iter(self._offers))]
                    self._offers[ref] = (time.monotonic(), names, targets, {})
                self.offer(ref, {key: value[0] for key, value in targets.items()})

    @staticmethod
    def _position(side):
        source = side.get("source", side)
        ref = SourceRef(**{key: source[key] for key in SourceRef.__dataclass_fields__})
        return dict(
            source=ref,
            name=side["name"],
            line=side["line"],
            column=side["column"],
            end_column=side["end_column"],
        )

    def _locate(self, side):
        ref = side["source"]
        library = self.libraries.get(ref.library_id)
        if library is None or library.wiki_id != ref.library_id:
            return None
        approved = self.approved(ref.library_id)
        if approved is None or ref not in approved:
            return None
        hits, _ = library_mentions(library, side["name"], approved=approved)
        return next(
            (
                hit
                for hit in hits
                if hit.article is None
                and hit.source == ref
                and (hit.name, hit.line, hit.column, hit.end_column)
                == (side["name"], side["line"], side["column"], side["end_column"])
            ),
            None,
        )

    def save(self, ref, selected):
        """Reject altered commands before any writes. Return results only for selected targets."""
        if type(ref) is not str or type(selected) is not dict or not selected:
            return None
        with self._lock:
            entry = self._offers.get(ref)
            if entry is None or time.monotonic() - entry[0] >= self.lifetime_seconds:
                return None
            _, names, targets, done = entry
            if any(key not in targets or targets[key][0] != value for key, value in selected.items()):
                return None
            results = {}
            for key in selected:
                if self.authorize(key, names) is not True:
                    results[key] = "denied"
                    continue
                if key in done:
                    results[key] = done[key]
                    continue
                alias, version, side = targets[key]
                try:
                    if isinstance(alias, tuple):
                        row = self.networks[key].act(key, side, "save_alias", expected=version)
                        result = "saved" if row["searchable"] else "stale"
                    else:
                        result = self._save_local(key, names, alias, version, side)
                except (LibraryError, NetworkError, DatabaseError, ValueError, OSError):
                    result = "stale"
                results[key] = result
                if result in ("saved", "exists"):
                    done[key] = result
            return results

    def _save_local(self, key, names, alias, revision, side):
        library = self.libraries.get(key)
        if library is None or library.wiki_id != key:
            return "stale"
        with library.locked():
            if library.revision() != revision:
                return "stale"
            hit = self._locate(side)
            if hit is None:
                return "stale"
            token = single_alias_token(hit, revision)
            scope = (key, token, alias)
            return save_library_alias(
                library,
                revision,
                token,
                alias,
                single=hit,
                approved=self.approved(key),
                confirmed=lambda *args: args == scope,
                authorize=lambda *args: args == scope and self.authorize(key, names) is True,
            )
