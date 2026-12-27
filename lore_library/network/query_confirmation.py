"""Plan one attribution from the current question's verified, authorized mentions."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Literal

from lore_library.files_candidates import Candidate, entity_candidates
from lore_library.files_mentions import Mention, SourceRef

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
    left_positions = {position(m) for m in left}
    right_positions = {position(m) for m in right}
    if not left_positions or not right_positions or left_positions & right_positions:
        return Confirmation(visible)
    relevant = [m for m in visible if m in left or m in right]
    candidates = entity_candidates(relevant, changed={m.source for m in relevant})
    pending, confirmed = [], []
    for pair in candidates.pairs:
        a, b = pair.left[0], pair.right[0]
        if a.source.library_id == b.source.library_id:
            continue
        x, y = position(a), position(b)
        # Both endpoints are relevant and the two groups are disjoint.
        if (x in left_positions) == (y in left_positions):
            continue
        key = frozenset((x, y))
        if key not in decisions:
            pending.append(pair)
        elif decisions[key] == "same":
            confirmed.append(pair)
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
