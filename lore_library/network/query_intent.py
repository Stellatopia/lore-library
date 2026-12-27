"""Question-only rules for one attribution. No retrieval, decisions or authorization."""

import re
from dataclasses import dataclass

_FACTS = (("项目", "金额|款项|经费|资金|预算|投资额"), ("收入", "支出"))
_TARGET = r"(?:机构|公司|单位|组织|实体|对象|人|主体)"
_SAME = rf"(?:(?<!不)同(?:一?(?:家|个)?{_TARGET}|一家)|(?<!同)一家{_TARGET})"
# "不同机构" alone describes a group. Only a comparison predicate asks us
# to decide identity. Its end also bounds the request, regardless of how
# the user introduces a subsequent instruction about the form of the answer.
_COMPARISON = re.compile(
    rf"(?:{_SAME}|相同|不同(?:的?{_TARGET})?)[吗么]|"
    r"(?:是否|是不是|能否|是|为)(?:为|是|属于|归给|归于|归到)?"
    rf"(?:{_SAME}|(?:相同|不同)(?:的?{_TARGET}|(?=[吗么？?，,。；;或]|$)))"
)
_NAMES = re.compile(r"(?:请问)?([\w·-]{2,40}?)[与和跟、，,]([\w·-]{2,40})")


@dataclass(frozen=True)
class FactRole:
    pattern: str
    owner: str | None

    def matches(self, name: str, text: str) -> bool:
        return (self.owner is None or self.owner == name) and re.search(self.pattern, text) is not None


@dataclass(frozen=True)
class AttributionIntent:
    main: str
    names: tuple[str, ...] = ()
    facts: tuple[FactRole, ...] = ()


def parse_attribution(question: str) -> AttributionIntent | None:
    """Return a named comparison or two required fact roles. None means separate use."""
    text = re.sub(r"\s+", "", question)
    comparison = _COMPARISON.search(text)
    if comparison:
        subjects = text[: comparison.start()].rstrip("，,。；;")
        main = subjects + comparison[0]
    else:
        if re.search("分别|各自|分列|不要合并", text):
            return None
        if not re.search(
            rf"{_SAME}|合并归属|归给|归于|归属|归到|总计|合计|汇总|收支|该机构|这家|其项目", text
        ):
            return None
        main = subjects = text

    for left, right in _FACTS:
        if (left in subjects and re.search(right, subjects)) or (left == "收入" and "收支" in subjects):
            facts = []
            for role in (left, right):
                owner = re.search(
                    rf"(?:^|[与和跟、，,])(?:请问)?([^与和跟、，,。？]{{2,40}})的(?:{role})", subjects
                )
                facts.append(FactRole(role, owner[1] if owner else None))
            return AttributionIntent(main, facts=tuple(facts))
    if comparison:
        names = _NAMES.fullmatch(subjects)
        # A bare comparison of a value (e.g. 金额是否相同) is not a pair.
        if not names and re.search(r"(?:相同|不同)[吗么]?$", comparison[0]):
            return None
        return AttributionIntent(main, names.groups() if names else ())
    return None
