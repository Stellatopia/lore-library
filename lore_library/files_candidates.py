"""Local screening of already verified mentions. A shared clue only warrants review."""

import re
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from heapq import merge
from itertools import groupby

from lore_library.files_mentions import Mention, SourceRef
from lore_library.files_relations import canonical_name


@dataclass(frozen=True)
class Candidate:
    left: tuple[Mention, ...]
    right: tuple[Mention, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Candidates:
    pairs: tuple[Candidate, ...]
    truncated: bool


# Limit context clues to the clause containing the occurrence. Bare years, industry
# words and entity types are too common to serve as independent search keys.
_ID = re.compile(
    r"^\s*[,，(（]?\s*(?:机构|单位|项目)?(?:编号|代码|登记号|注册号|ID)"
    r"\s*[:：为]?\s*([a-z0-9][a-z0-9_-]*)",
    re.I,
)
_PROPER = re.compile(
    r"(?:项目|计划|课题|工程|品牌|专名)\s*[:：为]\s*[「“《『]?([^」”》』，,。；;\s]{2,40})"
    r"|[「“《『]([^」”》』\n]{2,40}(?:项目|计划|课题|工程|品牌|基金|大学|公司))[」”》』]"
)
_DOMAIN = re.compile(r"(?:领域|行业)\s*[:：为]\s*[「“『]?([^」”』，,。；;\s]+)")
_ALIAS = re.compile(
    r"^\s*[,，(（]?\s*(?:以下简称|简称|又称|全称为?)\s*[:：]?\s*"
    r"[“「『\"]?([^”」』\"，,。；;）)\s]+)"
)
_SUFFIX = re.compile(r"(?:研究院|研究所|研究中心|实验室|有限公司|公司|大学|学院)$")
_BREAK = re.compile(r"[。！？；;!?\n]")


def _position(hit):
    source = hit.source
    return (
        source.library_id,
        source.source_id,
        source.version,
        source.content_sha256,
        source.path,
        hit.line,
        hit.column,
        hit.end_column,
    )


def _clues(hits):
    hit = hits[0]
    name = canonical_name(hit.name)
    clues = {("name", name)}
    stem = _SUFFIX.sub("", name)
    if len(stem) >= 3 and stem != name:
        clues.add(("near_name", stem))
    start = hit.context_offset
    before = _BREAK.split(hit.context[:start])[-1]
    after = _BREAK.split(hit.context[start + len(hit.name) :])[0]
    if match := _ID.match(after):
        clues.add(("identifier", canonical_name(match.group(1))))
    for part in (before, after):
        for labeled, quoted in _PROPER.findall(part):
            value = canonical_name(labeled or quoted)
            if value != name:
                clues.add(("proper_name", value))
        for value in _DOMAIN.findall(part):
            clues.add(("domain", canonical_name(value)))
    if match := _ALIAS.match(after):
        alias = canonical_name(match.group(1))
        if alias != name:
            clues.add(("alias", alias))
    return clues


def _reasons(left, right, a, b):
    x, y = left[0], right[0]
    if x.source == y.source and x.line == y.line and x.column < y.end_column and y.column < x.end_column:
        return ()
    name = canonical_name(x.name)
    if name == canonical_name(y.name):
        return (f"name:{name}",)
    common = a & b
    shared = {clue for clue in common if clue[0] not in ("alias", "domain")}
    for hit, other in ((x, b), (y, a)):
        name = canonical_name(hit.name)
        if ("alias", name) in other:
            shared.add(("abbreviation", name))
    types = [{m.entity_type for m in side if m.entity_type} for side in (left, right)]
    if all(types) and types[0].isdisjoint(types[1]):
        shared = {clue for clue in shared if clue[0] not in ("near_name", "proper_name")}
    if not shared:
        return ()
    shared.update(clue for clue in common if clue[0] == "domain")
    return tuple(f"{kind}:{value}" for kind, value in sorted(shared))


def _neighbors(keys, index):
    # Merge sorted postings lazily. A popular name need not materialize its
    # entire posting list before the first pair can be returned.
    postings = []
    for kind, value in keys:
        if kind not in ("domain", "alias"):
            postings.append(index[kind, value])
        if kind in ("name", "alias"):
            postings.append(index["alias" if kind == "name" else "name", value])
    for position, _ in groupby(merge(*postings)):
        yield position


def entity_candidates(
    mentions: Iterable[Mention], *, changed: Collection[SourceRef], limit: int = 100
) -> Candidates:
    """Screen one authorized snapshot. For a first pass supply all sources as changed.

    Each side retains all distinct evidence at one position. The caller owns
    authorization and the source scope, including any cross-library selection.
    A dense ambiguous bucket can exhaust the comparison budget before the
    output limit. Both cases set truncated so callers can retry a narrower scope.
    """
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    changed = set(changed)
    if not changed:
        return Candidates((), False)
    groups = defaultdict(dict)
    for hit in mentions:
        groups[_position(hit)][hit] = None
    sides = [tuple(groups[p]) for p in sorted(groups)]
    clues = [_clues(side) for side in sides]
    index = defaultdict(list)
    for i, keys in enumerate(clues):
        for key in keys:
            if key[0] != "domain":
                index[key].append(i)

    pairs = []
    remaining = max(4 * len(sides), limit + 1)
    for i, left in enumerate(sides):
        if left[0].source not in changed:
            continue
        for j in _neighbors(clues[i], index):
            right = sides[j]
            if i == j or (j < i and right[0].source in changed):
                continue
            if not remaining:
                return Candidates(tuple(pairs), True)
            remaining -= 1
            reasons = _reasons(left, right, clues[i], clues[j])
            if reasons:
                if len(pairs) == limit:
                    return Candidates(tuple(pairs), True)
                pairs.append(Candidate(left, right, reasons))
    return Candidates(tuple(pairs), False)
