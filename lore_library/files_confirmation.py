"""One read-only attribution over the source lines admitted by files ask."""

import json
import re
from collections import defaultdict
from dataclasses import asdict

from lore_library.citations import split_lines
from lore_library.clock import today
from lore_library.files_decisions import PATH, _position
from lore_library.files_mentions import SourceRef, _available, _hit, _pattern
from lore_library.network.query_confirmation import plan_confirmation, position

# A joint question does not turn every name in a paragraph into a candidate.
_FACTS = (("项目", "金额|款项|经费|资金|预算|投资额"), ("收入", "支出"))
_IDENTITY = re.compile(
    r"(?<!不)同(?:一家|一?(?:家|个)?(?:机构|公司|单位|组织|实体|对象|人|主体))|(?<!同)一家(?:机构|公司|单位)"
)
_NAMES = re.compile(r"^(?:请问)?([\w·-]{2,40}?)[与和跟、]([\w·-]{2,40}?)(?=是否|是不是|是同|为同)")
_SENTENCE = re.compile(r"[^。！？；;!?]+[。！？；;!?]?")
_SUBJECT = re.compile(
    r"[\w·-]{2,40}?(?=机构编号|编号|代码|登记号|注册号|[，,（(：:]|简称|承担|负责|参与|获得|"
    r"承接|开展|的?项目|的?金额|收入|支出|经费|预算|投资额|资金|款项)"
)


def _roles(question):
    identity = _IDENTITY.search(question)
    # A request to list the supporting quotes separately can accompany
    # an explicit identity question.
    if not identity and re.search("分别|各自|分列|不要合并", question):
        return None
    for left, right in _FACTS:
        if (left in question and re.search(right, question)) or (left == "收入" and "收支" in question):
            if identity or re.search(
                "合并归属|归给|归于|归属|归到|总计|合计|汇总|收支|该机构|这家|其项目", question
            ):
                return left, right
    # Explicit identity questions without fact labels need exactly two
    # named occurrences. Never split a larger pool by retrieval rank.
    if identity and re.search("是否|是不是|是同|为同|同一.+[吗么]", question):
        return ()
    return None


def _occurrences(library, excerpt, version, names):
    path = excerpt["path"]
    data = library.read_bytes(path)
    record = library.record_from_bytes(path, data)
    fields = record["frontmatter"]
    if (
        library.wiki_id != excerpt["library_id"]
        or not _available(fields, today())
        or record["source_id"] != excerpt["source_id"]
        or record["content_sha256"] != excerpt["content_sha256"]
        or record["stored_sha256"] not in (None, record["content_sha256"])
    ):
        return
    ref = SourceRef(library.wiki_id, record["source_id"], version, record["content_sha256"], path)
    source = library.source_view(path, data, fields)
    lines = split_lines(source.body)
    first, last = excerpt["start_line"], excerpt["end_line"]
    if not 1 <= first <= last <= len(lines) or "\n".join(lines[first - 1 : last]) != excerpt["text"]:
        return
    for number, line in enumerate(lines[first - 1 : last], first):
        for sentence in _SENTENCE.finditer(line):
            start = sentence.start() + len(sentence[0]) - len(sentence[0].lstrip())
            if names:
                for pattern in names:
                    for match in pattern.finditer(line, start, sentence.end()):
                        hit = _hit(ref, number, line, match)
                        yield hit, line[max(start, match.start() - 64) : sentence.end()], line
            elif match := _SUBJECT.match(line, start, sentence.end()):
                yield _hit(ref, number, line, match), line[start : sentence.end()], line


def _decisions(library, hits):
    if len(hits) < 2 or not library.git.tracked(PATH):
        return {}
    data = library.read_bytes(PATH)
    if data != library.git.content(library.git.head(), PATH):
        raise ValueError("uncommitted identity decisions")
    snapshot = json.loads(data)
    if not isinstance(snapshot["decisions"], list) or type(snapshot["truncated"]) is not bool:
        raise ValueError("invalid identity decisions")
    # A stale row can restrict reuse, never grant it. Match both endpoints
    # inside this library before considering any origin or status.
    current = {(m.source.path, m.line, m.column, m.end_column): m for m in hits}
    rows = defaultdict(list)
    for row in snapshot["decisions"]:
        pair = []
        valid = True
        for side in ("left", "right"):
            item = row[side][0]
            source = item["source"]
            hit = current.get((source["path"], item["line"], item["column"], item["end_column"]))
            if hit is None or source["library_id"] != library.wiki_id:
                break
            pair.append(position(hit))
            expected = _position(asdict(hit))
            if any(_position(entry) != expected for entry in row[side]):
                valid = False
            if row["origin"] == "compile" and hit.context != hits[hit]:
                valid = False
        if len(set(pair)) == 2:
            status = row["status"] if valid else "blocked"
            if row["reason"] == "conflicting_manual_decisions" or row["origin"] not in ("compile", "human"):
                status = "blocked"
            rows[frozenset(pair)].append((row["origin"], status))
    result = {}
    for key, choices in rows.items():
        manual = {s for origin, s in choices if origin == "human"}
        states = manual or {s for _, s in choices}
        status = next(iter(states)) if len(states) == 1 else "blocked"
        if status != "pending":
            if status not in ("same", "different", "revoked"):
                status = "blocked"
            result[key] = status, "human" if manual else "compile"
    return result


def attribution(question, drafts, run_id):
    # Bind names and facts to the same request. A separate output instruction
    # must neither cancel that request nor introduce new fact roles.
    question = re.sub(r"\s*([与和跟、])\s*", r"\1", question.strip())
    main = re.split(
        r"[。！？；;!?，,\s]\s*(?=(?:请)?(?:分别|各自|分列|列出|给出|说明|提供))", question, maxsplit=1
    )[0]
    roles = _roles(main)
    if roles is not None:
        question = main
    elif main != question:
        roles = _roles(question)
    if roles is None:
        return None
    names = ()
    if not roles and (match := _NAMES.match(question)):
        names = tuple(_pattern(name) for name in match.groups())
    # Bind each fact independently before looking for direct evidence.
    # A third subject cannot supply either of two explicitly named roles.
    owners = []
    for role in roles:
        owner = re.search(rf"(?:^|[与和跟、，])(?:请问)?([^与和跟、，。？\s]{{2,40}})的(?:{role})", question)
        owners.append(owner[1] if owner else None)
    left, right = [], []
    by_library = defaultdict(list)
    for number, draft in drafts.items():
        by_library[draft.library].append((number, draft.excerpt))
    local, visible = {}, {}
    for library, excerpts in by_library.items():
        with library.locked():
            hits = {}
            versions, revision = library.source_versions(), library.revision()
            for number, excerpt in excerpts:
                version = versions.get(excerpt["path"], revision)
                for hit, sentence, line in _occurrences(library, excerpt, version, names):
                    if hit in visible:
                        continue
                    if roles:
                        facts = sentence[len(hit.name) :]
                        a, b = (
                            (owner is None or owner == hit.name) and re.search(role, facts)
                            for role, owner in zip(roles, owners, strict=True)
                        )
                        if not (a or b):
                            continue
                        if a:
                            left.append(hit)
                        if b:
                            right.append(hit)
                    elif not names and hit.name not in question:
                        continue
                    hits[hit] = line
                    visible[hit] = dict(
                        source=asdict(hit.source),
                        name=hit.name,
                        line=hit.line,
                        column=hit.column,
                        end_column=hit.end_column,
                        context=sentence[: len(hit.name) + (128 if names else 64)],
                        evidence_id=f"E{number}",
                    )
            local.update(_decisions(library, hits))
    decisions = {key: state for key, (state, _) in local.items()}
    if names and names[0] != names[1]:
        left, right = ([hit for hit in visible if name.fullmatch(hit.name)] for name in names)
    elif not roles and len(visible) == 2:
        a, b = visible
        left, right = [a], [b]
    # A direct statement needs no link. Keep other, unresolved alternatives
    # out of the original prompt even when one occurrence covers both roles.
    direct = set(left) & set(right)
    if direct:
        return dict(status="direct", independent=[visible[m] for m in left if m in direct])
    plan = plan_confirmation(
        visible,
        allowed={m.source for m in visible},
        required=(left, right),
        decisions=decisions,
        include_local=True,
    )
    if plan.confirmed or plan.question:
        pair = plan.confirmed[0] if plan.confirmed else plan.question
        a, b = pair.left[0], pair.right[0]
        if a not in left:
            a, b = b, a
        result = dict(left=visible[a], right=visible[b], reasons=list(pair.reasons))
        if plan.confirmed:
            key = frozenset((position(a), position(b)))
            return dict(result, status="same", origin=local[key][1])
        return dict(result, status="pending", pair_ref=run_id)
    result = dict(status="insufficient", independent=[visible[m] for m in plan.independent])
    if len(left) == len(right) == 1:
        key = frozenset((position(left[0]), position(right[0])))
        if key in local:
            result["status"], result["origin"] = local[key]
    return result
