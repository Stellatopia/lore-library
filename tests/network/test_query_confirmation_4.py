"""#650. Repeat the real read paths with fixed local retrieval and no identity model."""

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
def test_network_answer_only_this_question(case, choice):
    case.service.model = Mock()
    ask = case.service.ask
    selection = choose(ask(NET, NETWORK_QUESTION, max_hops=2), choice)
    result = ask(NET, NETWORK_QUESTION, max_hops=2, selection=selection)
    assert result["confirmation"]["origin"] == "query-user"
    assert result["confirmation"]["status"] == choice
    assert "pair_ref" not in result["confirmation"]
    assert [r["text"] for r in result["references"]] == [case.sources[k].body for k in "ab"]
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
