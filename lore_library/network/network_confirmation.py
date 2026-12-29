"""Read-only, single-network attribution for the verified hits of one question."""

import re
from itertools import product
from uuid import uuid4

import psycopg

from lore_library import files_ask
from lore_library.files_mentions import SourceRef
from lore_library.library_disk import LibraryError
from lore_library.network import entity_decisions_store as store
from lore_library.network.query_confirmation import plan_confirmation, plan_prepared, position
from lore_library.network.query_intent import (
    AttributionIntent,
    direct_statement,
    parse_attributions,
    requested_facts,
)
from lore_library.network.rebuild import NetworkIndexService, network_uuid
from lore_library.network.service import NetworkError


def _evidence_groups(intent: AttributionIntent, hits):
    """Bind the parsed subjects or facts to this retrieval's mention positions."""
    if intent.names:
        return [[m for m in hits if m.name == name] for name in intent.names]
    groups = ([], [])
    if not intent.facts:
        return groups
    for hit in hits:
        after = hit.context[hit.context_offset + len(hit.name) :]
        clause = re.split(r"[。！？；;!?\n]", after, maxsplit=1)[0]
        for other in hits:
            if other.source == hit.source and other.line == hit.line and other.column >= hit.end_column:
                clause = clause[: other.column - hit.end_column]
        for group, role in zip(groups, intent.facts, strict=True):
            if role.matches(hit.name, clause):
                group.append(hit)
    return groups


def _whole_name(hit, original, hits):
    # A retrieved label can be a substring, even when the fragment starts
    # at that label. Check longer spans and the original's uncut neighbours.
    if any(
        other.source == hit.source
        and other.line == hit.line
        and other.column <= hit.column
        and other.end_column >= hit.end_column
        and len(other.name) > len(hit.name)
        for other in hits
    ):
        return False
    context, offset = original["context"], original["context_offset"]
    before, after = context[:offset], context[offset + len(hit.name) :]
    # A repeated label after a conjunction starts a separate occurrence.
    # Keep the preceding embedded label excluded by its own left boundary.
    if re.search(r"[\w·-]$", before) and not before.endswith(
        (hit.name + "与", hit.name + "和", hit.name + "跟")
    ):
        return False
    # With no separator, accept only a recognizable field or predicate.
    return not re.match(r"[\w·-]", after) or bool(
        re.match(r"(?:机构|单位)?(?:编号|代码|登记号|注册号)|的|承担|负责|收入|支出|项目为|金额为", after)
    )


def _original(index, conn, snapshot, hit):
    source = hit.source
    ref = dict(
        network_id=str(snapshot.network),
        library_id=source.library_id,
        source_id=source.source_id,
        path=source.path,
        version=source.version,
        content_sha256=source.content_sha256,
        name=hit.name,
        line=hit.line,
        column=hit.column,
        end_column=hit.end_column,
    )
    matches = [
        row
        for row in store._hits(index, conn, snapshot, ref)
        if all(type(row[k]) is type(v) and row[k] == v for k, v in ref.items())
    ]
    if len(matches) != 1:
        raise NetworkError("index-changed", "cannot locate a unique current original")
    return matches[0]


def _verify_fragment(hit, original):
    # #519 can begin mid-line or include adjacent lines. Compare just the
    # overlapping text at the exact occurrence, never a substring elsewhere.
    before = hit.context[: hit.context_offset].rsplit("\n", 1)[-1]
    after = hit.context[hit.context_offset :].split("\n", 1)[0]
    offset = original["context_offset"]
    context = original["context"]
    if not (
        after.startswith(hit.name)
        and context[:offset].endswith(before)
        and context[offset:].startswith(after)
    ):
        raise NetworkError("index-changed", "retrieved context no longer matches the original")


def _resolve(service, network, hits, left, right, *, named, grouped=False, partial=False):
    index = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    reader = store.EntityDecisionStore(index)
    decisions, rows, originals = {}, {}, {}
    sentences = {}
    clipped = False
    # Pin both admissions and library heads across get(). Its None alone does
    # not distinguish an invalid occurrence from an absent decision.
    with store._snapshot(index, network_uuid(network)) as (conn, snapshot):
        complete = set()
        for hit in dict.fromkeys([*left, *right]):
            key = position(hit)
            if key not in originals:
                originals[key] = _original(index, conn, snapshot, hit)
            _verify_fragment(hit, originals[key])
            if _whole_name(hit, originals[key], hits):
                sentence = _sentence(originals[key], hit)
                if sentence is None:
                    clipped = True
                    continue
                sentences[key] = sentence
                complete.add(key)
        left = [m for m in left if position(m) in complete]
        right = [m for m in right if position(m) in complete]
        if (grouped and partial) or (not left or not right) and (grouped or clipped):
            # Incomplete screening can support separate citations, never a link or a question.
            return dict(status="insufficient", independent=list(sentences.values()))
        if not left or not right:
            return dict(status="insufficient")
        right_positions = {position(n) for n in right}
        direct = next((m for m in left if position(m) in right_positions), None)
        if direct and not named:
            return dict(status="direct", left=sentences[position(direct)])
        if direct:
            # Two equal names require two whole positions after excluding
            # embedded matches. Duplicate citations cannot supply a side.
            if len(complete) != 2:
                return dict(status="insufficient")
            left = [m for m in left if position(m) == position(direct)]
            right = [m for m in right if position(m) != position(direct)]
        for a, b in product(left, right):
            key = frozenset((position(a), position(b)))
            if a.source.library_id == b.source.library_id or key in rows:
                continue
            x, y = originals[position(a)], originals[position(b)]
            row = reader.get(network, x, y)
            rows[key] = row
            if row is None:
                # Confirm absence under the same pins, including schema access.
                if not store._check(index, conn, snapshot, x, y):
                    raise NetworkError("index-changed", "decision evidence expired")
                pair, _, reverse = store._pair(x, y)
                if store._read(conn, snapshot.network, pair, x, y, reverse) is not None:
                    raise NetworkError("index-changed", "decision changed during query")
                continue
            state = row["decision"]
            if (
                state not in ("same", "different", "pending")
                or row["left"]["mention"] != x
                or row["right"]["mention"] != y
                or (state == "same" and row["may_link"] is not True)
            ):
                raise NetworkError("index-changed", "invalid decision")
            decisions[key] = state if state in ("same", "different") else "blocked"

    result = _select(hits, left, right, decisions, rows, originals)
    for side in ("left", "right"):
        if side in result:
            original = result[side]
            result[side] = next(sentences[key] for key in sentences if originals[key] == original)
    return result


def _select(hits, left, right, decisions, rows, originals):
    plan = plan_confirmation(
        hits, allowed={m.source for m in hits}, required=(left, right), decisions=decisions
    )
    pair = plan.confirmed[0] if plan.confirmed else plan.question
    if pair:
        a, b = pair.left[0], pair.right[0]
        if a not in left:
            a, b = b, a
        result = dict(left=originals[position(a)], right=originals[position(b)], reasons=list(pair.reasons))
        if plan.confirmed:
            return dict(result, status="same", origin=rows[frozenset((position(a), position(b)))]["source"])
        return dict(result, status="pending", pair_ref=uuid4().hex)
    for decision in ("pending", "different"):
        for row in rows.values():
            if row and row["decision"] == decision:
                result = dict(
                    left=row["left"]["mention"],
                    right=row["right"]["mention"],
                    origin=row["source"],
                    reasons=["decision:" + decision],
                )
                if decision == "pending":
                    key = store.pair_key(result["left"], result["right"])
                    return dict(result, status="management", management_key=key)
                return dict(result, status="different")
    return dict(status="insufficient")


def _sentence(original, hit):
    """Only quote an intact sentence at this occurrence inside the admitted context."""
    context, offset = original["context"], original["context_offset"]
    for match in re.finditer(r"[^。！？；;!?\n]+[。！？；;!?]?", context):
        if not match.start() <= offset < match.end():
            continue
        if match.start() == 0 and original["column"] - 1 > offset:
            return None
        if match.end() == len(context) and len(context) - offset - len(hit.name) >= 64:
            if not match[0].endswith(tuple("。！？；;!?")):
                return None
        before = hit.context[: hit.context_offset].rsplit("\n", 1)[-1]
        after = hit.context[hit.context_offset :].split("\n", 1)[0]
        prefix = context[match.start() : offset]
        suffix = context[offset : match.end()]
        if not after.startswith(suffix):
            return None
        if not before.endswith(prefix):
            if prefix not in ("前文：", "前文:"):
                return None
            prefix = ""
        return dict(original, context=prefix + suffix, context_offset=len(prefix))
    return None


def _independent_facts(service, network, requests, hits, found):
    """Recheck just the requested positions in this retrieval, without comparing identities."""
    facts = []
    if not requests:
        return facts
    index = NetworkIndexService(service.conninfo, service.libraries, service.lightrag)
    with store._snapshot(index, network_uuid(network)) as (conn, snapshot):
        for hit in hits:
            if hit.name not in requests or hit.article is not None:
                continue
            text = re.split(r"(?<=。)|\n", hit.context[hit.context_offset :], maxsplit=1)[0]
            if not direct_statement(requests, hit.name, text):
                continue
            original = _original(index, conn, snapshot, hit)
            _verify_fragment(hit, original)
            sentence = _sentence(original, hit)
            if sentence is None:
                continue
            offset = sentence["context_offset"]
            before = sentence["context"][:offset].strip()
            # A colon can introduce an attributed claim. Only a neutral section label is safe.
            if before not in ("", "前文：", "前文:"):
                continue
            if sentence["context"][offset:] != text:
                continue
            if text in _draft(found, original).excerpt["text"]:
                facts.append(dict(original, context=text, context_offset=0))
    return facts


def confirmation(service, build, question, found, max_hops, budget):
    intents = parse_attributions(question)
    if not intents:
        return []
    if budget is None:
        budget = files_ask.ask_settings()[1]
    network = found["network_id"]
    prepared = service.mention_candidates(
        network, question, found, expansion_budget=256, result_budget=16, evidence_chars=budget
    )
    if prepared["network_id"] != network or prepared["build_id"] != build["build_id"]:
        raise NetworkError("index-changed", "candidate scope changed")
    allowed = {
        SourceRef(m["library_id"], m["source_id"], m["version"], m["content_sha256"], m["path"])
        for m in build["mappings"].values()
        if m["network_id"] == network and m["library_id"] in build["selected"] and m["status"] == "approved"
    }
    hits = plan_prepared(prepared, allowed=allowed, required=None, decisions={}).independent
    groups = []
    for intent in intents:
        left, right = _evidence_groups(intent, hits)
        partial = prepared["truncated"] or not left or not right
        if partial and (len(intents) == 1 or not (left or right)):
            result = dict(status="insufficient")
        else:
            try:
                result = _resolve(
                    service,
                    network,
                    hits,
                    left,
                    right,
                    named=bool(intent.names),
                    grouped=len(intents) == 2,
                    partial=partial,
                )
            except (psycopg.Error, LibraryError, OSError) as exc:
                raise NetworkError("index-paused", "identity decisions unavailable") from exc
        if len(intents) == 2:
            result["comparison"] = intent.main
        groups.append(result)
    try:
        found["independent_facts"] = _independent_facts(
            service, network, requested_facts(question), hits, found
        )
    except (psycopg.Error, LibraryError, OSError) as exc:
        raise NetworkError("index-paused", "independent evidence unavailable") from exc
    if service._build(network) != build:
        raise NetworkError("index-changed", "network changed during confirmation")
    return [
        dict(
            result,
            network_id=network,
            build_id=build["build_id"],
            generation=build["generation"],
            question=question,
            max_hops=max_hops,
            evidence_chars=budget,
        )
        for result in groups
    ]


def _draft(found, hit):
    for kind, draft in found["evidence"]:
        if kind != "E":
            continue
        excerpt = draft.excerpt
        if (
            all(
                excerpt[k] == hit[k] for k in ("library_id", "source_id", "version", "content_sha256", "path")
            )
            and excerpt["start_line"] <= hit["line"] <= excerpt["end_line"]
        ):
            return draft
    raise NetworkError("index-changed", "missing evidence for confirmed occurrence")


def answer(service, found, started):
    result = found["confirmation"]
    state = result["status"]
    if "confirmations" in found or "independent" in result or result.get("origin") == "query-user":
        groups = found.get("confirmations", [result])
        status, text, refs, missing, layer = files_ask.group_answer(
            groups,
            lambda hit: _draft(found, hit),
            found.get("independent_facts", []),
            requested_facts(result["question"]),
        )
        if "independent" in result and "confirmations" not in found:
            status = "insufficient_evidence"
            missing = "缺少完整命中原句，无法确认双方身份。"
            text = f"{missing}\n{text}"
        response = service._response(
            result["network_id"],
            result["question"],
            status,
            text,
            refs,
            [],
            started,
            found=found,
            missing=missing,
            layer=layer,
        )
        response.update(confirmation=result, evidence=refs, items=[], rejected=[])
        if "confirmations" in found:
            response["confirmations"] = groups
        return response
    text = {
        "pending": "两处原文有共同线索。请确认是否为同一对象，再合并归属。",
        "management": "请到本网身份管理中确认，不能用本次选择覆盖。",
        "same": "本网已确认两处为同一对象。事实之间的关系仍需原文支持。",
        "different": "本网已确认是不同对象，请分开查看两处原文。",
        "direct": "以下原文可独立引用。",
        "insufficient": "缺少能核实双方归属的证据。",
    }[state]
    status = "pending_confirmation" if state == "pending" else "insufficient_evidence"
    refs = []
    drafts = {}
    if state in ("same", "different", "direct"):
        status = "grounded"
        for side in ("left", "right"):
            if side not in result:
                continue
            hit = result[side]
            number = len(refs) + 1
            draft = _draft(found, hit)
            drafts[number] = draft
            marker = f"E{number}"
            refs.append(files_ask.occurrence_reference(draft.excerpt, hit, marker))
            text += f"\n{files_ask._neutral_markers(hit['context'])} [{marker}]"
    response = service._response(
        result["network_id"],
        result["question"],
        status,
        text,
        refs,
        [],
        started,
        found=found,
        layer=files_ask._evidence_layer(drafts),
    )
    response.update(confirmation=result, evidence=refs)
    return response
