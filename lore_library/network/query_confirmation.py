"""Plan one attribution from the current question's verified, authorized mentions."""

import json
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from threading import Lock
from typing import Literal

from lore_library.files_candidates import Candidate, entity_candidates
from lore_library.files_mentions import Mention, SourceRef

CHOICES = {
    "same": "本次用户确认两处指向同一对象。事实之间的关系仍需原文支持。",
    "different": "本次用户确认是不同对象，分别列出两处原文。",
    "uncertain": "本次用户暂不确定。共同归属证据不足，分别列出原文。",
    "cancel": "本次用户取消确认。共同归属证据不足，分别列出原文。",
}


def valid_selection(value):
    return (
        isinstance(value, dict)
        and value.keys() == {"pair_ref", "choice"}
        and isinstance(value["pair_ref"], str)
        and bool(value["pair_ref"])
        and isinstance(value["choice"], str)
        and value["choice"] in CHOICES
    )


class PendingPairs:
    """Keep only fingerprints of recent questions, scoped to one running service."""

    limit = 256
    lifetime_seconds = 15 * 60

    def __init__(self):
        self._lock = Lock()
        self._pending = {}

    def _completed(self, answer):
        """Ordinary queries do not retain save offers."""

    def apply(self, selection, scope, groups):
        """Return visible groups, or None on rejection. Never expose an unused pair reference."""
        pending = [i for i, group in enumerate(groups) if group["status"] == "pending"]
        if not pending:
            return groups if selection is None else None
        details = [{k: v for k, v in group.items() if k != "pair_ref"} for group in groups]
        snapshot = json.dumps([scope, details], sort_keys=True, allow_nan=False)
        fingerprint = sha256(snapshot.encode()).digest()
        with self._lock:
            now = time.monotonic()
            if selection is not None:
                if not valid_selection(selection):
                    return None
                ref = selection["pair_ref"]
                saved = self._pending.get(ref)
                if saved is None or now - saved[0] >= self.lifetime_seconds or saved[1] != fingerprint:
                    return None
                del self._pending[ref]
                if saved[2] is not None:
                    self._decide(groups[pending.pop(0)], saved[2])
                self._decide(groups[pending.pop(0)], selection["choice"])
                if selection["choice"] in ("uncertain", "cancel"):
                    return [g for g in groups if g["status"] != "pending"]
            if pending:
                if len(self._pending) >= self.limit:
                    del self._pending[next(iter(self._pending))]
                ref = groups[pending[0]]["pair_ref"]
                prior = selection["choice"] if selection is not None else None
                self._pending[ref] = (now, fingerprint, prior)
                return groups[: pending[0] + 1]
        return groups

    @staticmethod
    def _decide(current, choice):
        current.pop("pair_ref")
        current.update(status=choice, origin="query-user")


type Position = tuple[SourceRef, int, int, int]
type Decision = Literal["same", "different", "revoked", "blocked"]


def position(hit: Mention) -> Position:
    """A decision covers the occurrence across direct and cited hits, in this exact version."""
    return hit.source, hit.line, hit.column, hit.end_column


@dataclass(frozen=True)
class Confirmation:
    independent: tuple[Mention, ...]
    pending: tuple[Candidate, ...] = ()
    confirmed: tuple[Candidate, ...] = ()
    truncated: bool = False

    @property
    def question(self) -> Candidate | None:
        # One confirmed route suffices. Incomplete screening cannot establish necessity.
        if self.confirmed or self.truncated or not self.pending:
            return None
        return self.pending[0]


def plan_confirmation(
    mentions: Iterable[Mention],
    *,
    allowed: Collection[SourceRef],
    required: tuple[Collection[Mention], Collection[Mention]] | None,
    decisions: Mapping[frozenset[Position], Decision],
    include_local: bool = False,
) -> Confirmation:
    """The caller supplies current scope and effective decisions for this question.

    Each required group contains alternative evidence for one side of the same
    attribution. None means separate answers. Only independent evidence can be
    used without a link. A pending pair never authorizes joint attribution.
    """
    scope = set(allowed)
    visible = tuple(dict.fromkeys(m for m in mentions if m.source in scope))
    if required is None:
        return Confirmation(visible)

    visible_set = set(visible)
    left, right = (set(group) & visible_set for group in required)
    relevant = [m for m in visible if m in left or m in right]
    by_position = defaultdict(list)
    for hit in relevant:
        by_position[position(hit)].append(hit)
    left_positions = {position(m) for m in left}
    right_positions = {position(m) for m in right}
    if not left_positions or not right_positions or left_positions & right_positions:
        return Confirmation(visible)

    # A current decision can link two names even when the originals share no clue.
    confirmed = []
    for key, decision in decisions.items():
        if decision != "same" or len(key) != 2:
            continue
        x, y = key
        if x in right_positions:
            x, y = y, x
        if (
            x in left_positions
            and y in right_positions
            and (include_local or x[0].library_id != y[0].library_id)
        ):
            confirmed.append(Candidate(tuple(by_position[x]), tuple(by_position[y]), ("decision:same",)))

    candidates = entity_candidates(relevant, changed={m.source for m in relevant})
    pending = []
    for pair in candidates.pairs:
        a, b = pair.left[0], pair.right[0]
        if not include_local and a.source.library_id == b.source.library_id:
            continue
        x, y = position(a), position(b)
        # Both endpoints are relevant and the two groups are disjoint.
        if (x in left_positions) == (y in left_positions):
            continue
        if frozenset((x, y)) not in decisions:
            pending.append(pair)
    return Confirmation(visible, tuple(pending), tuple(confirmed), candidates.truncated)


def plan_prepared(
    prepared: dict,
    *,
    allowed: Collection[SourceRef],
    required: tuple[Collection[str], Collection[str]] | None,
    decisions: Mapping[frozenset[Position], Decision],
) -> Confirmation:
    """Adapt one mention_candidates result. M references are local to that result."""
    contexts = {item["ref"]: item for item in prepared["model_inputs"]}
    hits = {}
    for item in prepared["candidates"]:
        ref = item["ref"]
        source = SourceRef(
            item["library_id"], item["source_id"], item["version"], item["content_sha256"], item["path"]
        )
        context = contexts[ref]
        endpoint = item["endpoint"] or {}
        hits[ref] = Mention(
            source,
            item["name"],
            item["line"],
            item["column"],
            item["end_column"],
            context["context"],
            context["offset"],
            article=endpoint.get("article"),
            citation=endpoint.get("citation"),
            role=endpoint.get("role"),
            entity_type=endpoint.get("type"),
            relation=endpoint.get("position"),
        )
    groups = None
    if required is not None:
        left, right = required
        groups = ([hits[key] for key in left], [hits[key] for key in right])
    result = plan_confirmation(hits.values(), allowed=allowed, required=groups, decisions=decisions)
    return replace(result, truncated=True) if prepared["truncated"] else result
