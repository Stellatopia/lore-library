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
from lore_library.network.query_intent import direct_statement

_SENTENCE = re.compile(r"[^。！？；;!?]+[。！？；;!?]?")
_SUBJECT = re.compile(
    r"[\w·-]{2,40}?(?=机构编号|编号|代码|登记号|注册号|[，,（(：:]|简称|承担|负责|参与|获得|"
    r"承接|开展|的?项目|的?金额|收入|支出|经费|预算|投资额|资金|款项)"
)


def _whole_name(line, match, start, end):
    # Check this occurrence, not the entire sentence. A longer name and a
    # separate mention of its substring can both occur on the same line.
    first, last = match.span()
    if first > start and line[first - 1] not in "与和跟" and re.match(r"[\w·-]", line[first - 1]):
        return False
    if last == end or line[last] in "与和跟是的" or not re.match(r"[\w·-]", line[last]):
        return True
    # A recognized fact or identifier may immediately follow the subject.
    subject = _SUBJECT.match(line, first, end)
    return subject is not None and subject.end() == last


def _verified_lines(library, excerpt, version):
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
        yield ref, number, line


def independent_facts(requests, drafts):
    facts = []
    if not requests:
        return facts
    for number, draft in drafts.items():
        library, excerpt = draft.library, draft.excerpt
        if excerpt["status"] != "current" or not any(name in excerpt["text"] for name in requests):
            continue
        with library.locked():
            version = library.source_versions().get(excerpt["path"], library.revision())
            for ref, line_no, line in _verified_lines(library, excerpt, version):
                for sentence in _SENTENCE.finditer(line):
                    text = sentence[0].strip()
                    for name in requests:
                        if direct_statement(requests, name, text):
                            facts.append(
                                dict(
                                    source=asdict(ref),
                                    line=line_no,
                                    context=text,
                                    evidence_id=f"E{number}",
                                    column=sentence.start() + 1,
                                )
                            )
    return facts


def _occurrences(library, excerpt, version, names):
    for ref, number, line in _verified_lines(library, excerpt, version):
        for sentence in _SENTENCE.finditer(line):
            start = sentence.start() + len(sentence[0]) - len(sentence[0].lstrip())
            if names:
                for pattern in names:
                    for match in pattern.finditer(line, start, sentence.end()):
                        if not _whole_name(line, match, start, sentence.end()):
                            continue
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


def attribution(intent, drafts, run_id):
    names = tuple(_pattern(name) for name in intent.names)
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
                    if intent.facts:
                        facts = sentence[len(hit.name) :]
                        a, b = (role.matches(hit.name, facts) for role in intent.facts)
                        if not (a or b):
                            continue
                        if a:
                            left.append(hit)
                        if b:
                            right.append(hit)
                    elif not names and hit.name not in intent.main:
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
    elif not intent.facts and len(visible) == 2:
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
