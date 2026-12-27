"""Synthetic #524 build inputs and a fixed Model. No network, credentials or graph writes."""

import json
from hashlib import sha256
from unittest.mock import Mock

import pytest
from network.test_entity_mentions import FIRST, NET, SECOND
from network.test_entity_mentions import build as build

from lore_library.knowledge.llm import ModelError, ModelResponse
from lore_library.network.entity_decision import decide_mentions
from lore_library.network.entity_mentions import library_mentions
from lore_library.network.service import NetworkError


def answer(request):
    data = json.loads(request.prompt)
    left, right = data["pairs"][0]
    return {
        "mentions": {
            left: {"quote": FIRST, "meaning": "果园里生长的水果", "label": "水果"},
            right: {"quote": SECOND, "meaning": "发布年度财报的企业", "label": "公司"},
        },
        "pairs": [{"left": left, "right": right, "decision": "different", "anchor": ""}],
    }


def fixed(reply=answer):
    model = Mock()
    model.complete.side_effect = lambda request: ModelResponse(json.dumps(reply(request)), None, {})
    return model


def test_two_apples_on_one_line_bind_separate_quotes_and_aliases(build):
    (a, b, *_), _ = build._prepare_mentions(NET, "苹果")
    before = [lib.git.head() for lib in build.libraries.values()]
    model = fixed()
    (result,) = decide_mentions(build, NET, [(a, b), (b, a), (a, b)], model)
    assert result["decision"] == "different"
    assert result["source"] == "model"
    assert [result[side]["alias"] for side in ("left", "right")] == ["苹果（水果）", "苹果（公司）"]
    assert [result[side]["mention"] for side in ("left", "right")] == [a, b]
    assert [result[side]["quote"] for side in ("left", "right")] == [FIRST, SECOND]
    model.complete.assert_called_once()
    request = model.complete.call_args.args[0]
    data = json.loads(request.prompt)
    assert len(data["pairs"]) == 1
    assert [m["offset"] for m in data["mentions"].values()] == [a["context_offset"], b["context_offset"]]
    assert all(set(m) == {"name", "context", "offset"} for m in data["mentions"].values())
    assert a["source_id"] not in request.prompt and NET not in request.prompt
    assert before == [lib.git.head() for lib in build.libraries.values()]


def candidates(*texts):
    """Use real occurrence offsets for short, fully synthetic fixture bodies."""
    hits = []
    for i, body in enumerate(texts):
        ref = {
            "network_id": NET,
            "library_id": f"lib-{i}",
            "path": "raw/articles/note.md",
            "source_id": f"source-{i}",
            "version": 3,
            "content_sha256": sha256(body.encode()).hexdigest(),
        }
        rows, _ = library_mentions("苹果", {ref["path"]: ref}, {ref["path"]: body}, {}, 1, None)
        hits.extend(rows)
    index = Mock()
    index._prepare_mentions.return_value = hits, []
    return index, hits


def company(request):
    data = json.loads(request.prompt)
    return {
        "mentions": {
            ref: {"quote": item["context"], "label": "公司", "meaning": "企业登记档案中的公司"}
            for ref, item in data["mentions"].items()
        },
        "pairs": [
            {"left": a, "right": b, "decision": "same", "anchor": "企号Q742"} for a, b in data["pairs"]
        ],
    }


def test_same_company_across_libraries_requires_an_anchor_in_both_originals():
    index, (a, b) = candidates("北岸的苹果登记企号Q742", "企号Q742对应苹果年度报告")
    model = fixed(company)
    (result,) = decide_mentions(index, NET, [(a, b)], model)
    assert (result["decision"], result["anchor"], result["source"]) == ("same", "企号Q742", "model")
    assert result["left"]["mention"]["library_id"] != result["right"]["mention"]["library_id"]
    assert result["right"]["meaning"] == "企业登记档案中的公司"
    index._prepare_mentions.assert_called_once_with(NET, "苹果")
    model.complete.assert_called_once()


def test_no_calls_for_no_conflict_forged_or_stale_source(build):
    (a, b, *_), _ = build._prepare_mentions(NET, "苹果")
    model = fixed()
    assert decide_mentions(build, NET, [], model) == []
    assert decide_mentions(build, NET, [(a, a), (a, {**b, "name": "梨"})], model) == []
    for change in (
        {"network_id": "other"},
        {"library_id": "absent"},
        {"version": 99},
        {"version": float(b["version"])},
        {"context": "伪造的原文"},
        {"column": 1},
        {"content_sha256": "wrong"},
    ):
        assert decide_mentions(build, NET, [(a, {**b, **change})], model) == []
    build.network.list_mappings.return_value[0]["status"] = "pending"
    assert decide_mentions(build, NET, [(a, b)], model) == []
    model.complete.assert_not_called()


@pytest.mark.parametrize("failure", [TimeoutError(), ModelError("runtime-unavailable", "private failure")])
def test_failure_never_retries_or_returns_provider_error(failure):
    index, hits = candidates(FIRST, SECOND)
    model = Mock()
    model.complete.side_effect = failure
    (result,) = decide_mentions(index, NET, [hits, hits], model)
    assert result["decision"] == "pending" and result["source"] is None
    assert result["anchor"] == ""
    assert "private failure" not in str(result)
    model.complete.assert_called_once()


@pytest.mark.parametrize(
    "problem",
    [
        "unrequested",
        "wrong-ref",
        "missing-side",
        "foreign-quote",
        "swapped-occurrence",
        "name-only",
        "no-meaning",
        "same-label",
        "conflict",
        "unknown-decision",
        "extra-fact",
        "overlong",
        "pending",
    ],
)
def test_invalid_replies_cannot_authorize_a_connection_or_a_split(problem):
    index, hits = candidates(f"{FIRST}，{SECOND}。")

    def reply(request):
        data = answer(request)
        (row,) = data["pairs"]
        a, b = data["mentions"].values()
        if problem == "unrequested":
            data["mentions"]["m9"] = a
        elif problem == "wrong-ref":
            row["left"] = "m9"
        elif problem == "missing-side":
            del data["mentions"][row["right"]]
        elif problem == "foreign-quote":
            a["quote"] = "苹果出现在未经准入的第三份文件"
        elif problem == "swapped-occurrence":
            a["quote"] = SECOND
        elif problem == "name-only":
            a["quote"] = "苹果"
        elif problem == "no-meaning":
            b["meaning"] = " "
        elif problem == "same-label":
            b["label"] = a["label"]
        elif problem == "conflict":
            data["pairs"].append({**row, "decision": "same"})
        elif problem == "unknown-decision":
            row["decision"] = "probably"
        elif problem == "extra-fact":
            row["relation"] = "owns"
        elif problem == "overlong":
            b["meaning"] = "文" * 81
        else:
            row["decision"] = "pending"
        return data

    (result,) = decide_mentions(index, NET, [hits], fixed(reply))
    assert result["decision"] == "pending" and result["source"] is None
    assert result["anchor"] == ""
    assert "未经准入" not in str(result)


@pytest.mark.parametrize("anchor", ["", "苹果", "公司", "企号Q742"])
def test_matching_name_and_type_or_one_sided_identifier_are_insufficient(anchor):
    index, hits = candidates("苹果公司登记企号Q742", "苹果公司公示企号Q730")

    def reply(request):
        data = company(request)
        data["pairs"][0]["anchor"] = anchor
        return data

    (result,) = decide_mentions(index, NET, [hits], fixed(reply))
    assert result["decision"] == "pending"


def test_budget_limits_are_checked_before_sending(monkeypatch):
    index, hits = candidates(*[str(i) * 64 + "苹果" + "东" * 64 for i in range(8)])
    model = fixed()
    monkeypatch.setenv("LORE_LIBRARY_ASK_EVIDENCE_CHARS", "1000")
    pairs = list(zip(hits[::2], hits[1::2], strict=True))
    assert [r["decision"] for r in decide_mentions(index, NET, pairs, model)] == ["pending"] * 4
    with pytest.raises(NetworkError, match="invalid-input"):
        decide_mentions(index, NET, pairs * 3, model)
    model.complete.assert_not_called()


def test_contradiction_inside_a_same_chain_does_not_block_an_independent_pair():
    index, (a, b, c, d, e) = candidates(*(f"苹果企号Q742分册{i}" for i in range(5)))

    def contradiction(request):
        data = company(request)
        data["pairs"][2].update(decision="different", anchor="")
        return data

    model = fixed(contradiction)
    results = decide_mentions(index, NET, [(a, b), (b, c), (a, c), (d, e)], model)
    assert [r["decision"] for r in results] == ["pending", "pending", "pending", "same"]
    model.complete.assert_called_once()


def test_only_explicit_ambiguity_compares_two_different_names(build):
    (a, *_), _ = build._prepare_mentions(NET, "苹果")
    (b, *_), _ = build._prepare_mentions(NET, "财报")

    def different_names(request):
        data = answer(request)
        data["mentions"]["m2"].update(label="报告", meaning="公司公开的年度报告")
        return data

    model = fixed(different_names)
    assert not decide_mentions(build, NET, [(a, b)], model)
    model.complete.assert_not_called()
    (result,) = decide_mentions(build, NET, [], model, ambiguous=[(a, b)])
    assert result["left"]["mention"] == a and result["right"]["mention"] == b
    model.complete.assert_called_once()


@pytest.mark.parametrize("text", ['{"pairs":[],"pairs":[]}', "not JSON", "[" * 2000, "x" * 16385])
def test_malformed_output_is_pending_and_never_echoed(text):
    index, hits = candidates(FIRST, SECOND)
    model = Mock()
    model.complete.return_value = ModelResponse(text, None, {})
    (result,) = decide_mentions(index, NET, [hits], model)
    assert result["decision"] == "pending"
    assert result["left"]["meaning"] == "依据不足，待确认"
    assert result["right"]["quote"] is None
    model.complete.assert_called_once()


def test_partial_number_is_not_a_shared_identifier():
    index, hits = candidates("苹果公司登记企号Q7421", "苹果公司公示企号Q7429")
    (result,) = decide_mentions(index, NET, [hits], fixed(company))
    assert result["decision"] == "pending"


def test_invalid_comparison_does_not_synthesize_a_new_pair():
    index, (a, b, c) = candidates("苹果企号Q742北区", "苹果企号Q742西区", "苹果企号Q742南区")

    def forged(request):
        data = company(request)
        data["pairs"].append({"left": "m1", "right": "m3", "decision": "same", "anchor": "企号Q742"})
        return data

    results = decide_mentions(index, NET, [(a, b), (b, c)], fixed(forged))
    assert [r["decision"] for r in results] == ["pending", "pending"]
    assert [(r["left"]["mention"], r["right"]["mention"]) for r in results] == [(a, b), (b, c)]


def test_repeated_identical_quote_cannot_bind_a_meaning_to_one_occurrence():
    index, (a, b, c) = candidates(FIRST + "，" + FIRST, SECOND)
    (result,) = decide_mentions(index, NET, [(b, c)], fixed())
    assert result["decision"] == "pending"
    assert result["left"]["quote"] is None


@pytest.mark.parametrize(
    "bodies,quotes,anchor,expected",
    [
        (
            ("苹果登记编号AB-729。", "档案中苹果编号AB-729。"),
            ("苹果登记编号AB-729", "苹果编号AB-729"),
            "编号AB-729",
            "same",
        ),
        (
            ("苹果登记编号AB-7291。", "档案中苹果编号AB-7299。"),
            ("苹果登记编号AB-729", "苹果编号AB-729"),
            "编号AB-729",
            "pending",
        ),
        (
            ("旧档AB729。苹果编号AB7291", "同页AB729。苹果编号AB7299"),
            ("苹果编号AB729", "苹果编号AB729"),
            "AB729",
            "pending",
        ),
        (("XAB729登记苹果。", "YAB729公示苹果。"), ("AB729登记苹果", "AB729公示苹果"), "AB729", "pending"),
        (
            ("东区称苹果为一家上市公司", "西区称苹果为一家上市公司"),
            ("苹果为一家上市公司", "苹果为一家上市公司"),
            "苹果为一家上市公司",
            "pending",
        ),
    ],
)
def test_shared_identifier_is_complete_at_the_cited_position(bodies, quotes, anchor, expected):
    index, hits = candidates(*bodies)

    def reply(request):
        data = company(request)
        for side, quote in zip(data["mentions"].values(), quotes, strict=True):
            side["quote"] = quote
        data["pairs"][0]["anchor"] = anchor
        return data

    (result,) = decide_mentions(index, NET, [hits], fixed(reply))
    assert result["decision"] == expected
    assert result["source"] == ("model" if expected == "same" else None)
    assert result["anchor"] == (anchor if expected == "same" else "")
