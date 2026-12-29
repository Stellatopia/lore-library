"""Question-only rules for one attribution. No retrieval, decisions or authorization."""

import re
from collections import defaultdict
from dataclasses import dataclass

_FACTS = (("项目", "金额|款项|经费|资金|预算|投资额"), ("收入", "支出"))
_TARGET = r"(?:机构|公司|单位|组织|实体|对象|人|主体)"
_SAME = rf"(?:(?<!不)同(?:一?(?:\s*[家个])?\s*{_TARGET}|一\s*家)|(?<!同)一家\s*{_TARGET})"
_LINK = r"(?:属于|归(?:属于?|[给于到为])?|是|为)"
# "不同机构" alone describes a group. Only a comparison predicate asks us
# to decide identity. Its end also bounds the request, regardless of how
# the user introduces a subsequent instruction about the form of the answer.
_COMPARISON = re.compile(
    # The requested operation bounds the subjects. A modal can use
    # either a yes/no form or a repeated verb around 不.
    r"(?:(?:[能是可]否|([能是可])\s*不\s*\1(?:以)?)\s*)?合并\s*归属(?:\s*[吗么])?|"
    rf"(?:{_SAME}|相同|不同(?:的?{_TARGET})?)\s*[吗么]|"
    rf"(?:(?:是否|是不是|能否)(?:\s*{_LINK})?|{_LINK})\s*"
    rf"(?:{_SAME}|(?:相同|不同)(?:(?:\s*的)?\s*{_TARGET}|(?=[\W吗么或]|(?:并)?请|分别|各自|分列|$)))"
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


def requested_facts(question: str):
    """Recognize separate, named questions that can be answered by a literal statement."""
    fields = "|".join(field for pair in _FACTS for field in pair)
    requests = defaultdict(list)
    for part in re.split(r"[？?；;。]", question):
        part = part.strip()
        date = re.fullmatch(
            r"([\w·-]{2,40}?)(?:(?:哪年|何时|什么时候)成立|的?成立(?:时间|年份)是(?:什么|哪年))", part
        )
        if date:
            requests[date[1]].append(
                (part, re.compile(r"成立于[0-9]{4}年(?:[0-9]{1,2}月(?:[0-9]{1,2}日)?)?[。.]?"))
            )
            continue
        amount = re.fullmatch(rf"([\w·-]{{2,40}}?)的?({fields})是多少", part)
        if amount and amount[2] != "项目":
            requests[amount[1]].append(
                (part, re.compile(rf"的?{amount[2]}(?:为|是|：|:)?[0-9]+(?:\.[0-9]+)?(?:万|亿)?元[。.]?"))
            )
    return requests


def direct_statement(requests, name, text):
    """Only a standalone statement of the requested field, never a join or an inference."""
    return text.startswith(name) and any(
        pattern.fullmatch(text[len(name) :]) for _, pattern in requests.get(name, ())
    )


def missing_facts(requests, facts):
    """Identify the specific requested fields still lacking an admitted statement."""
    texts = [fact["context"] for fact in facts]
    return [
        question
        for name, fields in requests.items()
        for question, pattern in fields
        if not any(text.startswith(name) and pattern.fullmatch(text[len(name) :]) for text in texts)
    ]


def parse_attributions(question: str) -> tuple[AttributionIntent, ...]:
    """Only two separate, explicit named comparisons can require a second choice."""
    parts = re.split(r"[？?；;]", question.strip().rstrip("？?"))
    parts = [part for part in parts if _COMPARISON.search(part) or not requested_facts(part)]
    if len(parts) == 2:
        first, second = map(parse_attribution, parts)
        if (
            first
            and second
            and first.names
            and second.names
            and not set(first.names).intersection(second.names)
            and all(_COMPARISON.search(part) for part in parts)
        ):
            return first, second
    single = parse_attribution(question)
    return (single,) if single else ()


def parse_attribution(question: str) -> AttributionIntent | None:
    """Return a named comparison or two required fact roles. None means separate use."""
    # Locate the whole predicate before removing spaces: a space may be
    # the only boundary between the comparison and a formatting request.
    comparison = _COMPARISON.search(question)
    if comparison:
        subjects = re.sub(r"\s+", "", question[: comparison.start()]).rstrip("，,。；;")
        predicate = re.sub(r"\s+", "", comparison[0])
        if predicate.startswith("合并归属"):
            # The comparison already consumes A不A questions. For a bare
            # operation, inspect only the instruction after the last fact,
            # keeping negation inside a named owner out of the decision.
            fields = "|".join(field for pair in _FACTS for field in pair)
            instruction = re.split(fields, subjects)[-1]
            if re.search("不|别|禁止|无需", instruction):
                return None
            if re.search("分别|各自|分列", subjects):
                return None
        # Comparing an attribute does not ask to link its owners.
        if re.search(r"(?:相同|不同)[吗么]?$", predicate) and any(
            re.search(rf"(?:{field})$", subjects) for pair in _FACTS for field in pair
        ):
            return None
        main = subjects + predicate
    else:
        text = re.sub(r"\s+", "", question)
        if re.search("分别|各自|分列|不要合并", text):
            return None
        if not re.search(rf"{_SAME}|归给|归于|归属|归到|总计|合计|汇总|收支|该机构|这家|其项目", text):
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
        # An unresolved subject still requires evidence, never a model decision.
        return AttributionIntent(main, names.groups() if names else ())
    return None
