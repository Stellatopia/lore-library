"""The scope of the home dialog (issue #360): @library, #network or a natural-language name.

A message selects at most two active personal libraries or one knowledge network. It never mixes
the two kinds and never falls back to every library when the scope is unclear: a missing,
duplicated or ambiguous name returns the candidates for the user to choose from. Explicit ``@`` and
``#`` mentions are read only at the start of the message, so an e-mail address or an issue number
inside the question is question text. Parsing only reads the given records; it does no retrieval
and calls no model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MENTION_END = ",，。？?！!：:；;、"
BETWEEN = " \t\r\n,，、;；"
BODY_LEAD = " \t\r\n,，。？?！!：:；;、"
EFFORT_HOPS = {"minimal": 0, "low": 1, "medium": 2, "high": 3}


class ScopeError(Exception):
    """A scope request the home dialog refuses, with a stable kind and a readable detail."""

    def __init__(self, kind, detail=""):
        self.kind = kind
        self.detail = detail
        super().__init__(detail or kind)


@dataclass(frozen=True)
class Candidate:
    """One selectable scope: a personal library or a knowledge network."""

    kind: str  # "library" or "network"
    id: str
    name: str
    label: str
    aliases: tuple[str, ...] = ()

    @property
    def value(self):
        return f"{self.kind}:{self.id}"


@dataclass(frozen=True)
class Selection:
    """The chosen scope: one or two libraries, or one network."""

    kind: str  # "libraries" or "network"
    ids: tuple[str, ...]
    labels: tuple[str, ...]


@dataclass(frozen=True)
class Outcome:
    """Either a resolved selection or the candidates that need the user's choice."""

    question: str
    selected: Selection | None = None
    candidates: tuple[Candidate, ...] = ()
    message: str = ""


def candidates(libraries, networks):
    """The selectable scope candidates of the active libraries and the knowledge networks."""
    found = []
    for record in libraries:
        name = record.get("name") or record["id"]
        title = record.get("title") or name
        aliases = tuple(dict.fromkeys(alias.casefold() for alias in (name, title) if alias))
        found.append(Candidate("library", record["id"], name, title, aliases))
    for record in networks:
        name = record.get("name") or record["id"]
        found.append(Candidate("network", record["id"], name, name, (name.casefold(),)))
    return found


def _selection(kind, chosen):
    return Selection(kind, tuple(item.id for item in chosen), tuple(item.label for item in chosen))


def _mentions(text):
    """The leading ``@``/``#`` mentions and the question left after them."""
    found = []
    index = 0
    length = len(text)
    while index < length and text[index] in BETWEEN:
        index += 1
    while index < length and text[index] in "@#":
        marker = text[index]
        index += 1
        if index < length and text[index] == '"':
            index += 1
            chars = []
            while index < length:
                char = text[index]
                if char == "\\" and index + 1 < length:
                    chars.append(text[index + 1])
                    index += 2
                    continue
                if char == '"':
                    index += 1
                    break
                chars.append(char)
                index += 1
            name = "".join(chars).strip()
        else:
            start = index
            while (
                index < length
                and not text[index].isspace()
                and text[index] not in MENTION_END
                and text[index] not in "@#"
            ):
                index += 1
            name = text[start:index].strip()
        if name:
            found.append((marker, name))
        while index < length and text[index] in BETWEEN:
            index += 1
        if index >= length or text[index] not in "@#":
            break
    rest = text[index:].strip().lstrip(BODY_LEAD).strip()
    return found, re.sub(r"\s+", " ", rest)


def _explicit(marker, names, libs, nets, question):
    pool = libs if marker == "@" else nets
    chosen, missing, ambiguous = [], [], []

    def remember(item):
        if all(existing.id != item.id for existing in chosen):
            chosen.append(item)

    for name in names:
        key = name.casefold()
        hits = [item for item in pool if key in item.aliases]
        if not hits:
            missing.append(name)
        elif len(hits) > 1:
            ambiguous.append(name)
            for item in hits:
                remember(item)
        else:
            remember(hits[0])
    if missing or ambiguous:
        offered = tuple(pool) if missing else tuple(chosen)
        parts = []
        if missing:
            kind = "个人库" if marker == "@" else "知识网"
            parts.append(f"没有找到{kind}：{'、'.join(marker + name for name in missing)}")
        if ambiguous:
            parts.append(f"有多个范围叫这个名字：{'、'.join(marker + name for name in ambiguous)}")
        parts.append("请选择要查的范围。")
        return Outcome(question=question, candidates=offered, message="；".join(parts))
    if marker == "@":
        if len(chosen) > 2:
            raise ScopeError("scope-too-many-libraries", "一次最多查两个个人库。")
        return Outcome(question=question, selected=_selection("libraries", chosen))
    if len(chosen) > 1:
        raise ScopeError("scope-too-many-networks", "一次只能查一个知识网。")
    return Outcome(question=question, selected=_selection("network", chosen))


def _occurrences(text, pool):
    spans = []
    for item in pool:
        for alias in item.aliases:
            start = text.find(alias)
            while start >= 0:
                spans.append((start, start + len(alias), item))
                start = text.find(alias, start + 1)
    # A longer name wins over a shorter name it contains, so "考勤和休假" does not also pick "考勤".
    spans.sort(key=lambda entry: (-(entry[1] - entry[0]), entry[0]))
    kept = []
    for entry in spans:
        if any(entry[0] < other[1] and other[0] < entry[1] for other in kept):
            continue
        kept.append(entry)
    kept.sort(key=lambda entry: entry[0])
    return kept


def _natural(message, libs, nets):
    pool = [*libs, *nets]
    folded = message.casefold()
    kept = _occurrences(folded, pool)
    if not kept:
        offered = tuple(pool)
        if not offered:
            return Outcome(question=message.strip(), message="还没有可选的个人库或知识网。")
        return Outcome(
            question=message.strip(),
            candidates=offered,
            message="没有认出要查的范围，请选择要查的范围。",
        )
    # Any alias that names more than one candidate is a duplicate name, not a selection of both.
    ambiguous = []
    matched = []
    for start, end, item in kept:
        span = folded[start:end]
        same = [entry for entry in pool if span in entry.aliases]
        if len(same) > 1:
            ambiguous.extend(entry for entry in same if entry not in ambiguous)
        elif item not in matched:
            matched.append(item)
    if ambiguous:
        offered = tuple(dict.fromkeys([*ambiguous, *matched]))
        names = "、".join(dict.fromkeys(folded[start:end] for start, end, _ in kept))
        return Outcome(
            question=message.strip(),
            candidates=offered,
            message=f"有重名或叫法一样的范围：{names}；请选择要查的范围。",
        )
    kinds = {item.kind for item in matched}
    if len(kinds) > 1:
        return Outcome(
            question=message.strip(),
            candidates=tuple(matched),
            message="同时提到了个人库和知识网，请选择要查的范围。",
        )
    if kinds == {"library"} and len(matched) > 2:
        raise ScopeError("scope-too-many-libraries", "一次最多查两个个人库。")
    if kinds == {"network"} and len(matched) > 1:
        raise ScopeError("scope-too-many-networks", "一次只能查一个知识网。")
    kind = "libraries" if matched[0].kind == "library" else "network"
    return Outcome(question=message.strip(), selected=_selection(kind, matched))


def parse_message(message, libraries, networks):
    """Resolve one dialog message to a scope and its question, or to a chooser."""
    text = (message or "").strip()
    found, question = _mentions(text)
    libs = candidates(libraries, ())
    nets = candidates((), networks)
    if found:
        markers = {marker for marker, _name in found}
        if len(markers) > 1:
            raise ScopeError("scope-mixed", "一次只查个人库或知识网中的一种，不能同时指定。")
        marker = next(iter(markers))
        names = list(dict.fromkeys(name for _marker, name in found))
        return _explicit(marker, names, libs, nets, question)
    return _natural(text, libs, nets)


def resolve_choice(value, libraries, networks):
    """Resolve a candidate chosen from the chooser form (``library:<id>`` or ``network:<id>``)."""
    kind, _, identifier = (value or "").partition(":")
    if kind == "library":
        pool = candidates(libraries, ())
        wanted = "libraries"
    elif kind == "network":
        pool = candidates((), networks)
        wanted = "network"
    else:
        raise ScopeError("scope-invalid", "这个范围选项不对。")
    hits = [item for item in pool if item.id == identifier]
    if not hits:
        raise ScopeError("scope-invalid", f"没有这个范围：{value}")
    return _selection(wanted, hits)


def resume_scope(values, libraries, networks):
    """Resolve each original selection against the active scope, including a second library."""
    choices = [resolve_choice(value, libraries, networks) for value in values]
    if len(choices) == 1:
        return choices[0]
    if any(item.kind != "libraries" for item in choices):
        raise ScopeError("scope-mixed", "只能选择一个知识网或两个个人库。")
    return Selection(
        "libraries", tuple(item.ids[0] for item in choices), tuple(item.labels[0] for item in choices)
    )


def hops_for_effort(effort, max_hops):
    """Retrieval hops for a Thinking Effort tier, capped by the validated service limit.

    ``effort`` is ``None`` for the default ``Low``, or one of ``Minimal``, ``Low``,
    ``Medium`` and ``High``; case and surrounding whitespace do not matter. ``max_hops``
    is the already validated non-negative service limit. An unknown tier raises
    ``ScopeError``; it is never treated as a higher tier.
    """
    if effort is None:
        tier = "low"
    elif isinstance(effort, str):
        tier = effort.strip().casefold()
    else:
        tier = None
    if tier not in EFFORT_HOPS:
        raise ScopeError("effort-invalid", f"检索档位只能是 Minimal、Low、Medium、High：{effort!r}")
    return min(EFFORT_HOPS[tier], max_hops)
