"""#650. Repeat the real read paths with fixed local retrieval and no identity model."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import jsonschema
import pytest
from network.test_home import create_library, post, upload
from network.test_home import env as env
from network.test_query_confirmation_2 import LEFT, QUESTION, RIGHT, Library
from network.test_query_confirmation_3 import NET, OTHER
from network.test_query_confirmation_3 import QUESTION as NETWORK_QUESTION
from network.test_query_confirmation_3 import case as case

from lore_library import files_ask
from lore_library.files_search import SearchOutcome
from lore_library.network import entity_decisions_store as store
from lore_library.network import query_confirmation
from lore_library.page import routes


@pytest.fixture
def files(env, monkeypatch):
    client = env["client"]
    lib = Library("a", [LEFT, RIGHT])
    monkeypatch.setattr(client.app.state.libraries, "get", {"a": lib}.get)
    monkeypatch.setattr(
        files_ask, "search_library", lambda library, *_: SearchOutcome(library.hits, {}, True, [])
    )

    def ask(selection=None, question=QUESTION):
        body = {"question": question}
        if selection is not None:
            body["selection"] = selection
        response = client.post("/v1/libraries/a/ask", json=body)
        assert response.status_code == 200, response.text
        assert not env["model"].requests
        result = response.json()
        schemas = client.app.openapi()["components"]["schemas"]
        jsonschema.validate(
            result, {"$ref": "#/components/schemas/Answer", "components": {"schemas": schemas}}
        )
        return result

    return lib, ask


def choose(result, choice="same"):
    assert result["grounding_status"] == "pending_confirmation"
    return {"pair_ref": result["confirmation"]["pair_ref"], "choice": choice}


def rejected(result):
    assert result["grounding_status"] == "failed"
    assert result["failure_reason"] == "invalid-selection"
    assert not result["references"] and not result["model_calls"]
    assert "confirmation" not in result
    assert "A7" not in str(result) and not result.get("items") and not result.get("evidence")


@pytest.mark.parametrize("choice", ["same", "different", "uncertain", "cancel"])
def test_files_answer_only_this_question(files, choice):
    lib, ask = files
    before = lib.data.copy()
    selection = choose(ask(), choice)
    result = ask(selection)
    assert result["confirmation"]["origin"] == "query-user"
    assert result["confirmation"]["status"] == choice
    assert "pair_ref" not in result["confirmation"]
    assert [ref["text"] for ref in result["references"]] == [LEFT, RIGHT]
    assert "本次" in result["answer"] and "[E1]" in result["answer"] and "[E2]" in result["answer"]
    assert ("证据不足" in result["answer"]) == (choice in ("uncertain", "cancel"))
    assert (result["missing"] is not None) == (choice in ("uncertain", "cancel"))
    assert [r["version"] for r in result["references"]] == [1, 2]
    assert lib.data == before
    rejected(ask(selection))
    assert choose(ask()) != selection


@pytest.mark.parametrize(
    "change", ["question", "column", "version", "withdraw", "revoked", "different", "same"]
)
def test_files_recheck(files, change):
    lib, ask = files
    selection = choose(ask())
    if change == "question":
        rejected(ask(selection, "有哪些项目？"))
        return
    if change == "column":
        lib.data["raw/notes/0.md"] = ("前言。" + LEFT).encode()
        lib.hits[0] = Library("a", ["前言。" + LEFT]).hits[0]
    elif change == "version":
        lib.source_versions = lambda: {"raw/notes/0.md": 5, "raw/notes/1.md": 2}
    elif change == "withdraw":
        lib.hits.pop()
    else:
        lib.decide(("human", change))
    rejected(ask(selection))


@pytest.mark.parametrize("choice", ["same", "different", "uncertain", "cancel"])
@pytest.mark.parametrize("whole", [True, False])
def test_network_answer_only_this_question(case, choice, whole):
    for chunk in case.data["chunks"]:
        source = case.sources[chunk["file_path"]]
        if whole:
            source.body = "前文：" + chunk["content"]
            chunk["content"] = source.body
        else:
            source.body += "未入选。"
    case.service.model = Mock()
    ask = case.service.ask
    selection = choose(ask(NET, NETWORK_QUESTION, max_hops=2), choice)
    result = ask(NET, NETWORK_QUESTION, max_hops=2, selection=selection)
    assert result["confirmation"]["origin"] == "query-user"
    assert result["confirmation"]["status"] == choice
    assert "pair_ref" not in result["confirmation"]
    assert [r["text"] for r in result["references"]] == [chunk["content"] for chunk in case.data["chunks"]]
    if whole:
        assert [r["text"] for r in result["references"]] == [case.sources[k].body for k in "ab"]
    else:
        assert "未入选" not in str(result) and "后文" not in str(result)
        assert result["confirmation"]["left"]["context_offset"] == 0
        assert result["confirmation"]["left"]["column"] == 4
    assert result["model_calls"] == 0
    rejected(ask(NET, NETWORK_QUESTION, max_hops=2, selection=selection))
    assert choose(ask(NET, NETWORK_QUESTION, max_hops=2)) != selection
    case.service.model.complete.assert_not_called()


@pytest.mark.parametrize(
    "change", ["network", "depth", "budget", "generation", "position", "withdraw", "management", "different"]
)
def test_network_recheck(case, change):
    ask = case.service.ask
    options = dict(network_id=NET, question=NETWORK_QUESTION)
    selection = choose(ask(**options))
    if change == "network":
        options["network_id"] = OTHER
    elif change == "depth":
        options["max_hops"] = 1
    elif change == "budget":
        options["evidence_chars"] = 5000
    elif change == "generation":
        case.build["generation"] += 1
    elif change == "position":
        case.sources["b"].body = "新增：" + case.sources["b"].body
    elif change == "withdraw":
        case.build["mappings"]["b", "b"]["status"] = "revoked"
    else:
        case.row = ("pending" if change == "management" else change, "user", "a", "b", None, None)
    rejected(ask(**options, selection=selection))


def test_expired_reference(files, monkeypatch):
    _, ask = files
    selection = choose(ask())
    clock = query_confirmation.time.monotonic
    monkeypatch.setattr(query_confirmation, "time", Mock(monotonic=lambda: clock() + 901))
    rejected(ask(selection))


def test_same_reference_cannot_answer_two_concurrent_requests(case):
    def resume(choice):
        return case.service.ask(NET, NETWORK_QUESTION, selection=dict(selection, choice=choice))

    selection = choose(case.service.ask(NET, NETWORK_QUESTION))
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(resume, ["same", "different"]))
    assert sorted(r["grounding_status"] for r in results) == ["failed", "grounded"]
    rejected(next(r for r in results if r["grounding_status"] == "failed"))


def test_reject_client_positions_and_boolean(env):
    client = env["client"]
    for extra in ({"column": 4}, {"left": {"line": 1}}, {"choice": True}, {"choice": "yes"}):
        response = client.post(
            "/v1/ask",
            json={"question": QUESTION, "selection": {"pair_ref": "anything", "choice": "same", **extra}},
        )
        assert response.status_code == 422
        assert not env["model"].requests


def test_home_two_libraries_recheck_and_render(env, monkeypatch):
    client = env["client"]
    ids = []
    hits = {}
    for name, line in (("alpha", LEFT), ("beta", RIGHT)):
        identifier, library = create_library(client, name, name)
        ids.append(identifier)
        path = upload(client, identifier, name + ".md", line)
        record = library.sources()[0]
        excerpt = dict(
            library_id=identifier,
            path=path,
            source_id=record["source_id"],
            content_sha256=record["content_sha256"],
            text=line,
            title=name,
            type="notes",
            status="current",
            start_line=1,
            end_line=1,
            page=None,
            file_line_start=1,
        )
        hits[identifier] = [dict(layer="raw", source_refs=[excerpt])]
    monkeypatch.setattr(
        files_ask, "search_library", lambda lib, *_: SearchOutcome(hits[lib.wiki_id], {}, True, [])
    )
    page = post(client, "/page/ask", data={"message": "@alpha @beta " + QUESTION})
    assert page.status_code == 200 and LEFT in page.text and RIGHT in page.text
    form = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]+)"', page.text))
    assert form["scope"] == "library:" + ids[0] and form["second_scope"] == "library:" + ids[1]
    for choice in ("same", "different", "uncertain", "cancel"):
        assert f'name="choice" value="{choice}"' in page.text
    resumed = post(client, "/page/ask", data=dict(form, choice="cancel"))
    assert resumed.status_code == 200 and "本次用户取消确认" in resumed.text
    assert "证据不足" in resumed.text and LEFT in resumed.text and RIGHT in resumed.text
    assert 'name="pair_ref"' not in resumed.text and not env["model"].requests
    replay = post(client, "/page/ask", data=dict(form, choice="same"))
    assert "确认已失效" in replay.text and LEFT not in replay.text and RIGHT not in replay.text


def test_two_occurrences_on_one_line_have_distinct_citations(files):
    lib, ask = files
    line = LEFT + RIGHT
    lib.data["raw/notes/0.md"] = line.encode()
    lib.hits = Library("a", [line]).hits
    result = ask(choose(ask(), "different"))
    assert [(r["evidence_id"], r["text"]) for r in result["references"]] == [("E1", LEFT), ("E2", RIGHT)]
    assert result["confirmation"]["right"]["column"] == len(LEFT) + 1


def test_multi_scope_cannot_shrink_or_expand(env, monkeypatch):
    client = env["client"]
    libraries = {"a": Library("a", [LEFT]), "b": Library("b", [RIGHT]), "c": Library("c", ["其他。"])}
    monkeypatch.setattr(client.app.state.libraries, "get", libraries.get)
    monkeypatch.setattr(
        files_ask, "search_library", lambda library, *_: SearchOutcome(library.hits, {}, True, [])
    )
    body = {"question": QUESTION, "library_ids": ["a", "b"]}
    selection = choose(client.post("/v1/ask", json=body).json())
    for ids in (["a"], ["a", "c"], ["a", "b", "c"]):
        rejected(client.post("/v1/ask", json=dict(body, library_ids=ids, selection=selection)).json())
    result = client.post("/v1/ask", json=dict(body, selection=selection)).json()
    assert [r["library_id"] for r in result["references"]] == ["a", "b"]
    assert not env["model"].requests


def test_network_home_uses_same_server_reference_across_requests(env, case, monkeypatch):
    client = env["client"]
    service = SimpleNamespace(
        conninfo=None,
        list_networks=lambda: [{"name": "alpha", "id": NET}],
        list_libraries=lambda _: [{"library_id": key} for key in "ab"],
    )
    runtime = SimpleNamespace(service=service, index=SimpleNamespace(lightrag=case.service.lightrag))
    monkeypatch.setattr(routes, "network_runtime", lambda _: runtime)
    monkeypatch.setattr(routes, "library_labels", lambda *_: {})
    for name in ("_build", "_library_info", "_verified_document"):
        monkeypatch.setattr(routes.NetworkQueryService, name, staticmethod(getattr(case.service, name)))
    page = post(client, "/page/ask", data={"message": "#alpha " + NETWORK_QUESTION})
    assert page.status_code == 200 and "待确认" in page.text
    form = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]+)"', page.text))
    assert form["scope"] == "network:" + NET
    resumed = post(client, "/page/ask", data=dict(form, choice="same"))
    assert resumed.status_code == 200 and "本次用户确认" in resumed.text
    assert "星桥" in resumed.text and "十万" in resumed.text
    assert "pair_ref" not in resumed.text and not env["model"].requests


@pytest.mark.parametrize("choice", ["same", "different", "uncertain", "cancel"])
@pytest.mark.parametrize("backend", ["files", "network"])
def test_independent_fact_with_citation(files, case, choice, backend, monkeypatch):
    lib, ask = files
    fact = "青松社成立于1998年。"
    unrelated = "松林社成立于2000年。"
    lib.data.update({"raw/notes/2.md": fact.encode(), "raw/notes/3.md": unrelated.encode()})
    lib.hits = Library("a", [LEFT, RIGHT, fact, unrelated]).hits
    case.add("c", fact)
    case.add("d", unrelated)
    case.service.model = Mock()
    question = (QUESTION if backend == "files" else NETWORK_QUESTION) + "青松社哪年成立？"
    search = Mock(wraps=files_ask.search_library)
    retrieve = Mock(wraps=case.service.lightrag.query_data)
    monkeypatch.setattr(files_ask, "search_library", search)
    monkeypatch.setattr(case.service.lightrag, "query_data", retrieve)

    def query(selection=None):
        if backend == "files":
            return ask(selection, question)
        return case.service.ask(NET, question, selection=selection)

    result = query(choose(query(), choice))
    assert result["confirmation"]["status"] == choice
    assert result["references"][-1]["text"] == fact
    assert result["references"][-1]["evidence_id"] == "E3"
    assert "1998年" in result["answer"] and "[E3]" in result["answer"]
    assert unrelated not in str(result) and len(result["references"]) == 3
    assert search.call_count + retrieve.call_count == 2
    assert all(x["library_id"] != "c" and y["library_id"] != "c" for x, y in case.hits)
    assert result["references"][-1]["version"] == (3 if backend == "files" else 2)
    assert not result["model_calls"]
    case.service.model.complete.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "新青松社成立于1998年。",
        "青松社与星河院同为一体，成立于1998年。",
        "青松社成立于1998年，和远山社为同一机构。",
        "青松社成立于1998年吗？",
        "戊社声称：青松社成立于1998年。",
        "戊社声称:青松社成立于1998年。",
        "戊社声称：前文：青松社成立于1998年。",
        "青松社成立于1998年。",
    ],
)
def test_no_unverified_independent_fact(files, case, text):
    lib, ask = files
    lib.data["raw/notes/2.md"] = text.encode()
    lib.hits = Library("a", [LEFT, RIGHT, text]).hits
    case.add("c", text)
    case.data["entities"][-1]["entity_name"] = "青松社"
    if text == "青松社成立于1998年。":
        lib.data["raw/notes/2.md"] = b"missing"
        case.sources["c"].fields["lore_valid_until"] = "2000-01-01"
    for fn, question in (
        (ask, QUESTION),
        (lambda s, q: case.service.ask(NET, q, selection=s), NETWORK_QUESTION),
    ):
        q = question + "青松社哪年成立？"
        result = fn(choose(fn(None, q), "different"), q)
        assert len(result["references"]) == 2 and "1998" not in str(result)
        assert not result["model_calls"]


def test_independent_source_withdrawn_after_question(files, case):
    lib, ask = files
    fact = "青松社成立于1998年。"
    lib.data["raw/notes/2.md"] = fact.encode()
    lib.hits = Library("a", [LEFT, RIGHT, fact]).hits
    case.add("c", fact)
    q = QUESTION + "青松社哪年成立？"
    network_q = NETWORK_QUESTION + "青松社哪年成立？"
    local = choose(ask(question=q))
    net = choose(case.service.ask(NET, network_q))
    lib.data["raw/notes/2.md"] = b"missing"
    case.build["mappings"]["c", "c"]["status"] = "revoked"
    rejected(ask(local, q))
    rejected(case.service.ask(NET, network_q, selection=net))


def test_multiple_independent_facts_on_one_subject(files, case):
    lib, ask = files
    fact = "青松社成立于1998年。"
    amount = "青松社的收入为12万元。"
    lib.data.update({"raw/notes/2.md": fact.encode(), "raw/notes/3.md": amount.encode()})
    lib.hits = Library("a", [LEFT, RIGHT, fact, amount]).hits
    case.add("c", fact)
    case.add("d", amount)
    for fn, question in (
        (ask, QUESTION),
        (lambda s, q: case.service.ask(NET, q, selection=s), NETWORK_QUESTION),
    ):
        q = question + "青松社哪年成立？青松社的收入是多少？"
        result = fn(choose(fn(None, q), "cancel"), q)
        assert [ref["text"] for ref in result["references"][2:]] == [fact, amount]
        assert "[E3]" in result["answer"] and "[E4]" in result["answer"]
        assert not result["model_calls"]


def test_clipped_network_fragment_cannot_hide_qualification(case):
    case.add("c", "青松社成立于1998年，尚未核实。")
    case.data["chunks"][-1]["content"] = "青松社成立于1998年"
    q = NETWORK_QUESTION + "青松社哪年成立？"
    result = case.service.ask(NET, q, selection=choose(case.service.ask(NET, q)))
    assert "1998" not in str(result) and len(result["references"]) == 2


DUAL = "甲院与乙社是否同一机构？丙院与丁社是否同一机构？"
LINES = ["甲院编号A7，项目甲。", "乙社编号A7，项目乙。", "丙院编号B8，收入三元。", "丁社编号B8，支出五元。"]


@pytest.fixture(params=["files", "network"])
def dual(request, files, case):
    if request.param == "files":
        lib, ask = files
        replacement = Library("a", LINES)
        lib.data, lib.hits, lib.mentions = replacement.data, replacement.hits, replacement.mentions
        return lambda selection=None, question=DUAL: ask(selection, question)
    case.data["chunks"].clear()
    case.data["entities"].clear()
    for key, line in zip("abcd", LINES, strict=True):
        case.add(key, line)
        case.data["entities"][-1]["entity_name"] = line[:2]
    case.service.model = Mock()

    def ask(selection=None, question=DUAL):
        result = case.service.ask(NET, question, selection=selection)
        case.service.model.complete.assert_not_called()
        return result

    return ask


@pytest.mark.parametrize("adjacent", ["丙院编号B8，项目秘密。", "戊社成立于1999年。"])
def test_dual_group_only_cites_its_sentence(dual, files, case, adjacent):
    lib = files[0]
    lines = [LINES[0] + adjacent, *LINES[1:]]
    lib.data["raw/notes/0.md"] = lines[0].encode()
    lib.hits = Library("a", lines).hits
    case.sources["a"].body = "前文：" + lines[0] + "后文。"
    case.data["chunks"][0]["content"] = lines[0]
    first = dual()
    hit = first["confirmation"]["left"]
    assert adjacent not in str(first)
    assert hit["context"].endswith(LINES[0])
    assert hit["column"] == (4 if "network_id" in hit else 1)
    if "context_offset" in hit:
        assert hit["context"][hit["context_offset"] :].startswith(hit["name"])
    stopped = dual(choose(first, "cancel"))
    assert adjacent not in str(stopped)
    assert stopped["references"][0]["text"] == hit["context"]
    second = dual(choose(dual(), "same"))
    assert adjacent not in str(second["references"]) and adjacent not in second["answer"]
    final = dual(choose(second, "different"))
    assert adjacent not in str(final["references"][:2])
    assert adjacent not in str(final["confirmations"][0])
    if adjacent.startswith("戊社"):
        assert adjacent not in str(final)
    assert [ref["start_line"] for ref in final["references"]] == [1] * 4


@pytest.mark.parametrize("position", [0, 1, 2])
def test_two_comparisons_and_one_independent_fact(dual, files, case, position):
    fact = "青松社成立于1998年。"
    lib = files[0]
    lib.data["raw/notes/4.md"] = fact.encode()
    lib.hits = Library("a", [*LINES, fact]).hits
    case.add("e", fact)
    parts = DUAL.rstrip("？").split("？")
    parts.insert(position, "青松社哪年成立")
    question = "？".join(parts) + "？"
    first = dual(question=question)
    assert first["confirmation"]["left"]["name"] == "甲院"
    assert not first["references"] and "1998" not in str(first)
    second = dual(choose(first, "different"), question)
    assert second["confirmation"]["left"]["name"] == "丙院"
    assert [g["status"] for g in second["confirmations"]] == ["different", "pending"]
    assert len(second["references"]) == 3 and "1998" in second["answer"]
    final = dual(choose(second), question)
    assert [g["status"] for g in final["confirmations"]] == ["different", "same"]
    assert [r["text"].removeprefix("前文：") for r in final["references"]] == [*LINES, fact]
    assert "[E5]" in final["answer"] and not final["missing"] and not final["model_calls"]


def test_combined_without_evidence_marks_all_gaps(dual, files, case):
    files[0].hits.clear()
    case.data["chunks"].clear()
    result = dual(question=DUAL + "青松社哪年成立？")
    assert result["grounding_status"] == "insufficient_evidence"
    assert not result["references"] and not result["model_calls"]
    assert all(name in result["missing"] for name in ("甲院", "丙院", "青松社"))
    assert "pair_ref" not in str(result)


def test_combined_missing_fact_is_explicit(dual):
    question = DUAL + "青松社哪年成立？"
    first = dual(question=question)
    second = dual(choose(first, "different"), question)
    final = dual(choose(second), question)
    assert len(final["references"]) == 4 and "青松社" in final["missing"]
    assert "证据不足" in final["answer"] and "青松社" in final["answer"]


def test_combined_missing_second_side_keeps_fact(dual, files, case):
    fact = "青松社成立于1998年。"
    lib = files[0]
    lib.data["raw/notes/3.md"] = fact.encode()
    lib.hits = Library("a", [*LINES[:3], fact]).hits
    case.data["chunks"].pop()
    case.add("e", fact)
    question = DUAL + "青松社哪年成立？"
    final = dual(choose(dual(question=question), "different"), question)
    assert [g["status"] for g in final["confirmations"]] == ["different", "insufficient"]
    assert "丙院" in final["missing"] and "青松社" not in final["missing"]
    assert "1998" in final["answer"] and "pair_ref" not in str(final)


def test_combined_files_budget_marks_skipped_fact(files, monkeypatch):
    lib, ask = files
    fact = "青松社成立于1998年。" + "甲" * 6000
    replacement = Library("a", [*LINES, fact])
    lib.data, lib.hits = replacement.data, replacement.hits
    monkeypatch.setattr(files_ask, "ask_settings", lambda: (5, 5000))
    question = DUAL + "青松社哪年成立？"
    second = ask(choose(ask(question=question), "different"), question)
    final = ask(choose(second), question)
    assert len(final["references"]) == 4 and "1998" not in str(final)
    assert "青松社" in final["missing"] and "证据不足" in final["answer"]


@pytest.mark.parametrize(
    "fragment,body",
    [
        ("甲院编号A7", "前文：甲院编号A7，" + "无关资料" * 15 + "。"),
        ("甲院编号A7，项目甲。", "戊社声称：甲院编号A7，项目甲。"),
        ("甲院编号A7，" + "甲" * 64, "甲院编号A7，" + "甲" * 64 + "。"),
    ],
)
def test_budget_fragment_cannot_expand_to_original_window(case, fragment, body):
    case.data["chunks"].clear()
    case.data["entities"].clear()
    for key, line in zip("abcd", LINES, strict=True):
        case.add(key, line)
        case.data["entities"][-1]["entity_name"] = line[:2]
    case.data["chunks"][0]["content"] = fragment
    case.sources["a"].body = body
    material = case.service.materials(NET, DUAL)
    prepared = case.service.mention_candidates(
        NET, DUAL, material, expansion_budget=256, result_budget=16, evidence_chars=60000
    )
    budget = len(json.dumps(prepared["model_inputs"][0], ensure_ascii=False))
    result = case.service.ask(NET, DUAL, evidence_chars=budget)
    assert not result["references"] and not result["model_calls"]
    assert "甲院" in result["missing"] and "丙院" in result["missing"]
    assert "pair_ref" not in str(result) and "无关资料" not in str(result)
    assert "戊社" not in str(result)


def test_combined_network_budget_preserves_only_admitted_sentences(case):
    case.data["chunks"].clear()
    case.data["entities"].clear()
    for key, line in zip("abcd", LINES, strict=True):
        case.add(key, line)
        case.data["entities"][-1]["entity_name"] = line[:2]
    fact = "青松社成立于1998年。"
    case.add("e", fact)
    case.data["chunks"].insert(0, case.data["chunks"].pop())
    question = DUAL + "青松社哪年成立？"
    material = case.service.materials(NET, question)
    prepared = case.service.mention_candidates(
        NET, question, material, expansion_budget=256, result_budget=16, evidence_chars=60000
    )
    budget = sum(len(json.dumps(item, ensure_ascii=False)) for item in prepared["model_inputs"][:2])
    result = case.service.ask(NET, question, evidence_chars=budget)
    assert [r["text"].removeprefix("前文：") for r in result["references"]] == [LINES[0], fact]
    assert result["references"][0]["text"] == prepared["model_inputs"][1]["context"]
    assert "甲院" in result["missing"] and "丙院" in result["missing"]
    assert "青松社" not in result["missing"] and "pair_ref" not in str(result)
    assert "证据不足" in result["answer"] and not result["model_calls"]


def test_single_clipped_sentence_retains_other_side(case):
    case.sources["a"].body += "未入选。"
    selection = choose(case.service.ask(NET, NETWORK_QUESTION))
    case.hits.clear()
    case.data["chunks"][0]["content"] = case.data["chunks"][0]["content"].removesuffix("。")
    rejected(case.service.ask(NET, NETWORK_QUESTION, selection=selection))
    result = case.service.ask(NET, NETWORK_QUESTION)
    assert result["grounding_status"] == "insufficient_evidence" and result["missing"]
    assert [r["text"] for r in result["references"]] == [case.data["chunks"][1]["content"]]
    assert "未入选" not in str(result) and "星桥" not in str(result)
    assert "pair_ref" not in str(result) and not result["model_calls"] and not case.hits


def test_two_independent_questions(dual):
    first = dual()
    assert first["confirmation"]["left"]["name"] == "甲院"
    assert "丙院编号" not in str(first["confirmation"])
    second = dual(choose(first))
    assert second["confirmation"]["left"]["name"] == "丙院"
    assert second["confirmation"]["right"]["name"] == "丁社"
    assert [g["status"] for g in second["confirmations"]] == ["same", "pending"]
    assert len(second["references"]) == 2
    assert choose(second)["pair_ref"] != choose(first)["pair_ref"]
    rejected(dual(choose(second), DUAL.replace("乙社", "乙院")))
    rejected(dual(choose(first)))
    final = dual(choose(second, "different"))
    assert [g["status"] for g in final["confirmations"]] == ["same", "different"]
    assert all(g["origin"] == "query-user" for g in final["confirmations"])
    assert "pair_ref" not in str(final["confirmations"])
    assert [r["evidence_id"] for r in final["references"]] == ["E1", "E2", "E3", "E4"]
    assert all(line in final["answer"] for line in LINES)
    assert final["answer"].index("[E2]") < final["answer"].index("不同对象") < final["answer"].index("[E3]")
    rejected(dual(choose(second)))
    assert dual()["confirmation"]["left"]["name"] == "甲院"


@pytest.mark.parametrize("choice", ["uncertain", "cancel"])
def test_stop_after_first_gap(dual, choice):
    result = dual(choose(dual(), choice))
    assert [g["status"] for g in result["confirmations"]] == [choice]
    assert result["missing"] and "甲院" in result["missing"] and "丙院" not in result["missing"]
    assert len(result["references"]) == 2 and "pair_ref" not in str(result)


@pytest.mark.parametrize(
    "suffix",
    [
        "丙院与丁社的项目是否相同？",
        "丙院与丁社是否同一行业？",
        "乙社与甲院是否同一机构？",
        "丙院与丁社的项目分别是什么？",
        "丙院与丁社是否同一机构？戊社与己院是否同一机构？",
    ],
)
def test_only_two_independent_identity_questions(dual, suffix):
    question = DUAL.split("？")[0] + "？" + suffix
    result = dual(choose(dual(question=question)), question)
    assert result["grounding_status"] == "grounded" and "pair_ref" not in str(result)


def test_no_extra_retrieval_or_budget_for_second_group(dual, case, monkeypatch):
    calls = []
    prepare = case.service.mention_candidates

    def capture(*args, **kwargs):
        calls.append(kwargs)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(case.service, "mention_candidates", capture)
    first = dual()
    second = dual(choose(first, "different"))
    result = dual(choose(second))
    assert [g["status"] for g in result["confirmations"]] == ["different", "same"]
    assert len(calls) in (0, 3)
    assert all(c == dict(expansion_budget=256, result_budget=16, evidence_chars=60000) for c in calls)


def test_recheck_both_groups_before_second_answer(dual, case, files):
    second = dual(choose(dual()))
    files[0].data["raw/notes/0.md"] = b"deleted"
    case.build["mappings"]["a", "a"]["status"] = "revoked"
    rejected(dual(choose(second, "different")))


def test_missing_side_does_not_trigger_a_second_question(dual, files, case):
    files[0].hits.pop()
    case.data["chunks"].pop()
    result = dual(choose(dual()))
    assert [g["status"] for g in result["confirmations"]] == ["same", "insufficient"]
    assert "丙院" in result["missing"] and "pair_ref" not in str(result)
    assert all(line in result["answer"] for line in LINES[:2])


def test_second_group_already_decided(dual, files, case, monkeypatch):
    lib = files[0]
    lib.mentions = Library("a", LINES).mentions[2:]
    for mention in lib.mentions:
        mention["name"] = mention["name"][:2]
        mention["end_column"] = 3
    lib.decide(("human", "different"))

    original = store.EntityDecisionStore.get

    def get(reader, network, left, right):
        case.row = ("different", "user", "c", "d", None, None) if left["library_id"] == "c" else None
        return original(reader, network, left, right)

    monkeypatch.setattr(store.EntityDecisionStore, "get", get)
    result = dual(choose(dual()))
    assert [g["status"] for g in result["confirmations"]] == ["same", "different"]
    assert len(result["references"]) == 4 and "pair_ref" not in str(result)


def test_changed_decision_after_first_choice(dual, files, case):
    second = dual(choose(dual()))
    for mention in files[0].mentions[:2]:
        mention["name"] = mention["name"][:2]
        mention["end_column"] = 3
    files[0].decide(("human", "different"))
    case.row = ("different", "user", "a", "b", None, None)
    rejected(dual(choose(second)))


def test_group_order_follows_question_not_retrieval(dual, files, case):
    files[0].hits.reverse()
    case.data["chunks"].reverse()
    second = dual(choose(dual()))
    if "evidence_id" in second["confirmation"]["left"]:
        assert second["confirmation"]["left"]["evidence_id"] == "E3"
        assert second["confirmation"]["right"]["evidence_id"] == "E4"
    final = dual(choose(second, "different"))
    assert [r["text"].removeprefix("前文：").removesuffix("后文。") for r in final["references"]] == LINES
    for group, start in zip(final["confirmations"], (1, 3), strict=True):
        if "evidence_id" in group["left"]:
            assert group["left"]["evidence_id"] == f"E{start}"
            assert group["right"]["evidence_id"] == f"E{start + 1}"


@pytest.mark.parametrize("choice", ["uncertain", "cancel"])
def test_second_gap_preserves_first_choice(dual, choice):
    second = dual(choose(dual()))
    result = dual(choose(second, choice))
    assert [g["status"] for g in result["confirmations"]] == ["same", choice]
    assert "丙院" in result["missing"] and "甲院" not in result["missing"]
    assert len(result["references"]) == 4 and "pair_ref" not in str(result)
