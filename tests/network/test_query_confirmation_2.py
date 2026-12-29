"""#647. Real files ask routes and layout, fixed retrieval, in-memory raw files."""

import json
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import jsonschema
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lore_library import files_ask
from lore_library.files_decisions import PATH
from lore_library.files_mentions import Mention, SourceRef
from lore_library.files_search import SearchOutcome
from lore_library.knowledge.llm import ModelResponse
from lore_library.library_disk import DiskLibrary
from lore_library.network.query_intent import parse_attribution

QUESTION = "项目和金额能否归给同一家机构？"
LEFT = "星河院编号A7，项目：探月。"
RIGHT = "远山社编号A7，金额十万元。"


class Library(DiskLibrary):
    def __init__(self, name, lines):
        self._lock = RLock()
        self._wiki_id = name
        self.path = Path(name)
        self.data = {f"raw/notes/{i}.md": line.encode() for i, line in enumerate(lines)}
        self.git = SimpleNamespace(
            tracked=lambda path: path in self.data,
            head=lambda: "head",
            content=lambda _, path: self.data[path],
        )
        self.hits = []
        self.mentions = []
        for i, record in enumerate(self.sources()):
            path = record["path"]
            line = lines[i]
            ref = SourceRef(name, record["source_id"], i + 1, record["content_sha256"], path)
            excerpt = dict(
                asdict(ref),
                title="材料",
                type="notes",
                status="current",
                text=line,
                start_line=1,
                end_line=1,
                page=None,
                file_line_start=1,
            )
            self.hits.append(dict(layer="raw", source_refs=[excerpt]))
            self.mentions.append(asdict(Mention(ref, line[:3], 1, 1, 4, line, 0)))

    def config(self):
        return {"wiki_id": self.wiki_id}

    def revision(self):
        return 9

    def source_versions(self):
        return {path: i + 1 for i, path in enumerate(self.data)}

    def read_bytes(self, path):
        return self.data[path]

    def sources(self):
        return [self.record_from_bytes(p, b) for p, b in self.data.items() if p.startswith("raw/")]

    def decide(self, *choices):
        a, b = self.mentions[:2]
        rows = [
            dict(left=[b], right=[a], origin=origin, status=status, reason="review")
            for origin, status in choices
        ]
        self.data[PATH] = json.dumps(dict(decisions=rows, truncated=False)).encode()


@pytest.fixture
def ask(tmp_path, monkeypatch):
    contract = (
        Path(__file__).resolve().parents[2] / "specs/contracts/files/library-search-and-ask.openapi.json"
    )
    schemas = json.loads(contract.read_text())["components"]["schemas"]
    app = FastAPI()
    app.include_router(files_ask.ask_router)
    app.state.runtime_dir = tmp_path
    app.state.qmd = object()
    app.state.qmd_home = None
    app.state.model = Mock()
    app.state.model.complete.return_value = ModelResponse(
        text=json.dumps(dict(status="answered", answer="探月 [E1]", missing=None)),
        usage=dict(input_tokens=10, output_tokens=5, reasoning_tokens=0, cached_tokens=None),
        record=dict(label="ask"),
    )
    monkeypatch.setattr(
        files_ask, "search_library", lambda library, *_: SearchOutcome(library.hits, {}, True, [])
    )

    def post(*libraries, question=QUESTION):
        app.state.libraries = {lib.wiki_id: lib for lib in libraries}
        body = {"question": question}
        url = f"/v1/libraries/{libraries[0].wiki_id}/ask"
        if len(libraries) > 1:
            body["library_ids"] = list(app.state.libraries)
            url = "/v1/ask"
        original = [lib.data.copy() for lib in libraries]
        response = client.post(url, json=body)
        assert response.status_code == 200, response.text
        assert original == [lib.data for lib in libraries]
        result = response.json()
        jsonschema.validate(
            result, {"$ref": "#/components/schemas/Answer", "components": {"schemas": schemas}}
        )
        calls = app.state.model.complete.call_args_list
        assert [call.args[0].label for call in calls] == ["ask"] * result["model_calls"]
        app.state.model.complete.reset_mock()
        return result

    with TestClient(app) as client:
        yield post


@pytest.mark.parametrize("right,reason", [(RIGHT, "identifier:a7"), ("星河院，金额十万元。", "name:星河院")])
def test_multi(ask, right, reason):
    a, b = Library("a", [LEFT]), Library("b", [right])
    result = ask(a, b)
    assert result["grounding_status"] == "pending_confirmation"
    assert result["model_calls"] == 0
    pair = result["confirmation"]
    assert reason in pair["reasons"]
    for side, lib, marker in (("left", a, "E1"), ("right", b, "E2")):
        hit = pair[side]
        assert hit["evidence_id"] == marker
        assert hit["source"]["version"] == 1 != lib.revision()
        for field in ("source", "name", "line", "column", "end_column", "context"):
            assert hit[field] == lib.mentions[0][field]
    assert pair["pair_ref"] != ask(a, b)["confirmation"]["pair_ref"]


def test_local_decision_only_covers_original_pair(ask):
    lib = Library("a", [LEFT, RIGHT])
    assert ask(lib)["grounding_status"] == "pending_confirmation"
    lib.decide(("compile", "different"), ("human", "same"))
    result = ask(lib)
    assert result["confirmation"]["status"] == "same"
    assert result["confirmation"]["origin"] == "human"
    assert result["grounding_status"] == "grounded"
    lib.hits.pop()
    assert ask(lib, Library("b", [RIGHT]))["grounding_status"] == "pending_confirmation"


@pytest.mark.parametrize("status", ["different", "revoked", "blocked"])
def test_restricted(ask, status):
    lib = Library("a", [LEFT, RIGHT])
    lib.decide(("compile", "same"), ("human", status))
    result = ask(lib)
    assert result["confirmation"]["status"] == status
    assert len(result["confirmation"]["independent"]) == 2
    assert result["model_calls"] == 0
    assert "pair_ref" not in result["confirmation"]


def test_missing_and_unrelated(ask):
    lib = Library("a", [LEFT])
    result = ask(lib)
    assert result["grounding_status"] == "insufficient_evidence"
    assert result["missing"] and [m["context"] for m in result["confirmation"]["independent"]] == [LEFT]
    assert result["model_calls"] == 0
    ordinary = ask(lib, question="有哪些项目？")
    assert ordinary["grounding_status"] == "grounded" and ordinary["model_calls"] == 1
    assert "confirmation" not in ordinary


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", 9),
        ("content_sha256", "0" * 64),
        ("source_id", "unrelated"),
        ("name", "别家院"),
        ("context", "别家院，金额十万元。"),
        ("context_offset", 1),
        ("column", 2),
        ("line", 2),
        ("end_column", 5),
        ("path", "raw/notes/other.md"),
        ("library_id", "other"),
    ],
)
def test_old_or_unrelated_decision_never_links(ask, field, value):
    lib = Library("a", [LEFT, RIGHT])
    hit = lib.mentions[1]
    (hit["source"] if field in hit["source"] else hit)[field] = value
    lib.decide(("human", "same"))
    result = ask(lib)
    assert result["confirmation"]["status"] in ("blocked", "pending")
    assert result["model_calls"] == 0
    if field == "version":
        assert result["confirmation"]["status"] == "blocked"


def test_current_source_required_and_no_hidden_sentence(ask):
    lib = Library("a", ["旁注。" + LEFT + "私人备注。", RIGHT])
    pair = ask(lib)["confirmation"]
    assert pair["left"]["column"] == 4
    assert pair["left"]["context"] == LEFT
    lib.data["raw/notes/1.md"] = "新版本".encode()
    result = ask(lib)
    assert result["confirmation"]["status"] == "insufficient"
    assert RIGHT not in str(result) and "新版本" not in str(result)
    assert result["model_calls"] == 0


def test_corrupt_record_is_a_failure_not_a_question(ask):
    lib = Library("a", [LEFT, RIGHT])
    lib.data[PATH] = b"{"
    result = ask(lib)
    assert result["grounding_status"] == "failed"
    assert result["failure_reason"] == "internal-error"
    assert "confirmation" not in result and result["model_calls"] == 0


def test_conflicting_manual_and_incomplete_compilation_do_not_grant_identity(ask):
    lib = Library("a", [LEFT, RIGHT])
    lib.decide(("human", "same"), ("human", "different"))
    assert ask(lib)["confirmation"]["status"] == "blocked"
    lib = Library("a", [LEFT + "补" * 70, RIGHT])
    lib.mentions[0]["context"] = lib.mentions[0]["context"][:67]
    lib.decide(("compile", "same"))
    assert ask(lib)["confirmation"]["status"] == "blocked"


def test_explicit_names_and_separate_question(ask):
    lib = Library("a", [LEFT, RIGHT])
    assert ask(lib, question="星河院和远山社是否为同一家机构？")["confirmation"]["status"] == "pending"
    result = ask(lib, question="分别列出项目和金额")
    assert result["model_calls"] == 1 and "confirmation" not in result
    lib.decide(("compile", "pending"))
    assert ask(lib)["confirmation"]["status"] == "pending"
    lib.decide(("compile", "same"))
    assert ask(lib)["confirmation"]["status"] == "same"


def test_wiki_hit_uses_only_cited_original_lines(ask):
    lib = Library("a", [LEFT, RIGHT])
    path = "wiki/references/entry.md"
    lib.data[path] = "概述中的别名不作为原文。".encode()
    refs = [hit["source_refs"][0] for hit in lib.hits]
    for i, ref in enumerate(refs, 1):
        ref["cited_by"] = [dict(path=path, key=f"k{i}")]
    lib.hits = [dict(layer="wiki", filename=path, title="概述", match_line=1, source_refs=refs)]
    result = ask(lib)
    assert result["evidence_layer"] == "wiki"
    assert result["confirmation"]["left"]["context"] == LEFT
    assert result["confirmation"]["right"]["context"] == RIGHT
    assert "概述" not in str(result) and result["model_calls"] == 0


def test_no_shared_clue_and_no_joint_inference_from_industry(ask):
    a = Library("a", ["星河院，行业：光学，项目：探月。"])
    b = Library("b", ["远山社，行业：光学，金额十万元。"])
    result = ask(a, b)
    assert result["confirmation"]["status"] == "insufficient"
    assert len(result["confirmation"]["independent"]) == 2
    assert result["model_calls"] == 0


def test_no_decision_from_untracked_file_or_hidden_source(ask):
    lib = Library("a", [LEFT, RIGHT])
    lib.decide(("human", "same"))
    lib.git.tracked = lambda _: []
    assert ask(lib)["confirmation"]["status"] == "pending"
    lib.data["raw/notes/1.md"] = b"---\nlore_status: expired\n---\n" + RIGHT.encode()
    result = ask(lib)
    assert result["confirmation"]["status"] == "insufficient"
    assert RIGHT not in str(result)
    assert result["model_calls"] == 0


def test_budget_does_not_reintroduce_skipped_side(ask, monkeypatch):
    monkeypatch.setenv("LORE_LIBRARY_ASK_EVIDENCE_CHARS", "1000")
    lib = Library("a", [LEFT, RIGHT + "长" * 1100])
    result = ask(lib)
    assert result["confirmation"]["status"] == "insufficient"
    assert len(result["confirmation"]["independent"]) == 1
    assert RIGHT not in str(result)


def test_same_line_different_positions_from_compilation(ask):
    a, b = "银河天文研究院", "银河天文研究所"
    line = f"{a}与{b}是不同机构。"
    lib = Library("a", [line])
    source = SourceRef(**lib.mentions[0]["source"])
    lib.mentions = []
    for name in (a, b):
        offset = line.index(name)
        lib.mentions.append(
            asdict(Mention(source, name, 1, offset + 1, offset + 1 + len(name), line, offset))
        )
    lib.decide(("compile", "different"))
    result = ask(lib, question=f"{a}与{b}是同一家机构吗？")
    assert result["confirmation"]["status"] == "different"
    assert [m["column"] for m in result["confirmation"]["independent"]] == [1, len(a) + 2]
    assert len(result["references"]) == 1
    assert result["model_calls"] == 0


def test_two_hits_on_one_named_side_cannot_substitute_for_missing_name(ask):
    lib = Library("a", [LEFT, "星河院，金额十万元。"])
    result = ask(lib, question="星河院和远山社是否为同一家机构？")
    assert result["confirmation"]["status"] == "insufficient"
    assert result["model_calls"] == 0


def test_direct_statement_does_not_send_unresolved_alternative_to_model(ask):
    direct = "星河院，项目：探月，金额十万元。"
    result = ask(Library("a", [direct]), Library("b", [RIGHT]))
    assert result["model_calls"] == 0
    assert result["grounding_status"] == "grounded"
    assert [ref["text"] for ref in result["references"]] == [direct]
    assert RIGHT not in str(result)


@pytest.mark.parametrize("revoked", [False, True])
@pytest.mark.parametrize(
    "question",
    [
        "星河院和远山社是否为同一家机构？请分别列出依据。",
        "星河院和远山社是否为不同机构？",
        "星河院 与 远山社 ， 是否为 不同机构 ？ 并请分别列出依据。",
        "星河院 和 远山社 是否相同 ？ 请分列依据。",
        "星河院 跟 远山社 是否不同？",
        "星河院和远山社是否不同 请分别列出依据。",
        "星河院 与 远山社 是否 相同 并请分别列出依据。",
        "星河院 和 远山社 属于 同一家机构 吗？",
        "星河院和远山社 属于 同一 机构 吗？",
        "星河院和远山社是否不同：请分别列出依据。",
        "星河院 ， 远山社 是否不同？",
        "星河院 和 远山社 同一家机构吗？请分列依据。",
        "星河院的项目和远山社的金额能否归给同一家？请分别列出依据。",
        "星河院的项目与远山社的金额能否合并归属，并请分别列依据。",
        "远山社的金额与星河院的项目能否合并归属分别列依据。",
        "项目和金额是否归同一家？并请分别列出依据。",
        "星河院的项目与远山社的金额是否归属同一机构 请分别列出依据。",
        "星河院的项目和远山社的金额。能否归给同一家？",
    ],
)
def test_separate_evidence_still_requires_identity(ask, revoked, question):
    if revoked:
        lib = Library("a", [LEFT, RIGHT])
        lib.decide(("human", "revoked"))
        libraries = [lib]
    else:
        libraries = [Library("a", [LEFT]), Library("b", [RIGHT])]
    result = ask(*libraries, question=question)
    assert result["model_calls"] == 0
    assert result["confirmation"]["status"] == ("revoked" if revoked else "pending")


@pytest.mark.parametrize("include_right", [False, True])
@pytest.mark.parametrize(
    "question",
    [
        "星河院的项目和远山社的金额是否属于同一家机构？",
        "星河院和远山社是否为同一家机构？请分别列出项目和金额。",
        "星河院和远山社属于同一家机构吗？",
        "星河院 与 远山社 是否 不同 并请分别列出项目和金额。",
        "星河院和远山社是否为同一家机构？并请分别列出项目和金额。",
        "星河院 和 远山社 ， 是否为 不同机构 ？ 并请分别列出项目和金额。",
        "星河院 与 远山社 是否相同 ？ 再说明项目和金额。",
        "星河院 的 项目 与 远山社 的 金额 是否 属于 同一家机构 ？ 并请列出依据。",
        "星河院 与 远山社是否为同一家机构，请分列项目和金额。",
        "星河院和远山社是否为同一家机构 请分别列出项目和金额。",
        "星河院的项目 和 远山社的金额是否属于同一家机构？",
    ],
)
def test_each_requested_fact_stays_with_its_named_subject(ask, include_right, question):
    libraries = [Library("x", ["云舟所，项目：造船，金额九元。"]), Library("a", [LEFT])]
    if include_right:
        libraries.append(Library("b", [RIGHT]))
    result = ask(*libraries, question=question)
    assert result["model_calls"] == 0 and "云舟所" not in str(result)
    pair = result["confirmation"]
    if include_right:
        assert pair["status"] == "pending"
        assert (pair["left"]["name"], pair["right"]["name"]) == ("星河院", "远山社")
    else:
        assert pair["status"] == "insufficient"
        assert [hit["name"] for hit in pair["independent"]] == ["星河院"]


@pytest.mark.parametrize(
    "question",
    [
        "项目和金额这两个字段是否必须合并为一列？",
        "不同机构的项目和金额分别是什么？",
        "不同机构 的 项目 和 金额 ， 分别 是什么 ？",
        "不同机构的项目和金额有哪些？",
        "两家机构的金额是否相同？",
        "请分别列出 星河院 和 远山社 的收入和支出。",
        "不同公司的项目和金额请各自列出。",
    ],
)
def test_independent_questions_do_not_request_identity(ask, question):
    result = ask(Library("a", [LEFT, RIGHT]), question=question)
    assert result["model_calls"] == 1 and "confirmation" not in result


def test_named_subject_with_both_facts_cannot_replace_other_subject(ask):
    a = Library("a", ["星河院编号A7，项目：探月，金额五元。"])
    b = Library("b", [RIGHT])
    result = ask(a, b, question="远山社的金额与星河院的项目是否属于同一机构？")
    assert result["confirmation"]["status"] == "pending"
    assert result["confirmation"]["right"]["name"] == "远山社"
    assert result["model_calls"] == 0


@pytest.mark.parametrize(
    "predicate",
    [
        "是否为不同机构",
        "是否为同一家机构",
        "相同吗",
        "不同吗",
        "是否相同",
        "是否不同",
        "属于同一家机构吗",
        "是否属于同一家机构",
    ],
)
def test_shared_intent_binds_two_names_before_output_instructions(predicate):
    question = f"星河院和远山社{predicate}"
    intent = parse_attribution(question)
    assert intent is not None and intent.names == ("星河院", "远山社")
    assert not intent.facts
    assert parse_attribution(f"星河院 和 远山社 ， {predicate} ？ 并请给出项目和金额。") == intent
    assert parse_attribution(question + "？另附双方收支。") == intent
    assert parse_attribution(question + " 请分别列出项目和金额。") == intent
    assert parse_attribution(question + " 并请分别列出依据。") == intent


def test_shared_intent_preserves_reversed_fact_owners():
    intent = parse_attribution("远山社 的 金额 与 星河院 的 项目 是否 属于 同一家机构 ？ 另列收入与支出。")
    project, amount = intent.facts
    assert not intent.names
    assert project.owner == "星河院" and amount.owner == "远山社"
    assert project.matches("星河院", "项目：探月") and amount.matches("远山社", "金额十万元")
    assert not project.matches("远山社", "项目：探月")
    assert not amount.matches("云舟所", "金额九元")
    assert parse_attribution("不同机构 的 金额 与 项目 分别 是什么？") is None


@pytest.mark.parametrize("predicate", ["是否相同？", "是否不同 请分别列出依据。"])
def test_attribute_comparison_keeps_the_original_answer_path(ask, predicate):
    lib = Library("a", ["星河院编号A7，金额五万元。", RIGHT])
    question = "星河院 的 金额 与 远山社 的 金额 " + predicate
    assert parse_attribution(question) is None
    result = ask(lib, question=question)
    assert result["model_calls"] == 1 and "confirmation" not in result


def test_unbound_identity_question_keeps_only_named_evidence(ask):
    result = ask(Library("a", [LEFT]), Library("b", [RIGHT]), question="星河院与谁是否相同？请分别列出依据。")
    assert result["model_calls"] == 0 and result["missing"]
    assert result["confirmation"]["status"] == "insufficient"
    assert [hit["name"] for hit in result["confirmation"]["independent"]] == ["星河院"]


@pytest.mark.parametrize("expected", ["revoked", "blocked", "insufficient"])
def test_embedded_name_cannot_replace_a_restricted_or_missing_side(ask, expected):
    lib = Library("a", [LEFT, RIGHT])
    if expected == "revoked":
        lib.decide(("human", "revoked"))
    elif expected == "blocked":
        lib.decide(("human", "same"), ("human", "different"))
    else:
        lib.hits.pop()
    other = Library("x", ["新远山社编号A7，金额九元。", "远山社分院编号A7，金额八元。"])
    result = ask(other, lib, question="星河院和远山社属于同一家机构吗？")
    assert result["model_calls"] == 0
    assert result["confirmation"]["status"] == expected
    assert "pair_ref" not in result["confirmation"]
    assert {m["source"]["library_id"] for m in result["confirmation"]["independent"]} == {"a"}


@pytest.mark.parametrize("prefix", ["新远山社编号A7，", "远山社分院编号A7。", "新远山社与"])
def test_independent_occurrence_after_longer_name_keeps_original_columns(ask, prefix):
    result = ask(Library("a", [LEFT]), Library("b", [prefix + RIGHT]), question="星河院和远山社是否相同？")
    pair = result["confirmation"]
    assert pair["status"] == "pending" and result["model_calls"] == 0
    assert pair["right"]["name"] == "远山社"
    assert pair["right"]["column"] == len(prefix) + 1
    assert pair["right"]["end_column"] == len(prefix) + 4


@pytest.mark.parametrize("a,b", [("星河院", "星河院"), ("银河天文研究院", "银河天文研究所")])
def test_complete_named_mentions_still_reach_screening(ask, a, b):
    result = ask(
        Library("a", [a + "，项目：探月。"]),
        Library("b", [b + "，金额九元。"]),
        question=f"{a}和{b}是否为同一家机构？",
    )
    pair = result["confirmation"]
    assert pair["status"] == "pending" and result["model_calls"] == 0
    assert (pair["left"]["name"], pair["right"]["name"]) == (a, b)
