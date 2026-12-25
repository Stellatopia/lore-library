"""The behavior of the two cross-library routes on the ``files`` storage: ``POST /v1/search``
and ``POST /v1/ask``.

Two libraries, a source of the same name in both, an expired source, and a library that cannot
be used: these tests record what the implementation does today. No real QMD and no real model
run here: ``SearchQmd`` replays QMD's JSON and a scripted model answers in order.
"""

import json
from datetime import date

import jsonschema
import pytest
from test_ask import ScriptedModel, answer_json, e_header
from test_files_search import SearchQmd, replay, upload
from test_files_search_multi import article_for

from files.files_tools import service
from lore_library import files_ask

SEARCH = "/v1/search"
ASK = "/v1/ask"
ARTICLE = "wiki/references/annual-leave.md"
LEAVE_A = "全职员工每年享有十天年假，按入职日期折算。\n"
LEAVE_B = "兼职员工每年享有五天年假，按入职日期折算。\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A started service with an empty library root, a QMD of the test and a scripted model."""
    monkeypatch.delenv("LORE_LIBRARY_ASK_ARTICLES", raising=False)
    monkeypatch.delenv("LORE_LIBRARY_ASK_EVIDENCE_CHARS", raising=False)
    monkeypatch.setattr(files_ask, "today", lambda: date(2026, 12, 20))
    fake = SearchQmd()
    model = ScriptedModel()
    with service(monkeypatch, tmp_path, qmd=fake, model=model) as client:
        yield {"client": client, "fake": fake, "model": model, "tmp_path": tmp_path}


def make_library(client, name, title):
    """A library made through the API and opened, as a route that writes a file needs it."""
    made = client.post("/v1/libraries", json={"name": name, "title": title})
    assert made.status_code == 201, made.text
    library_id = made.json()["id"]
    return library_id, client.app.state.libraries.get(library_id)


def create_library(client, name, title):
    """A library made through the API and not opened by the route."""
    made = client.post("/v1/libraries", json={"name": name, "title": title})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def archive(client, library_id):
    revision = client.get(f"/v1/libraries/{library_id}").headers["etag"].strip('"')
    answer = client.post(f"/v1/libraries/{library_id}/archive", headers={"If-Match": f'"{revision}"'})
    assert answer.status_code == 200, answer.text


def add_source(client, library, library_id, filename, text, title="年假规定"):
    """Upload a source of ``filename`` and an article citing it from ``ARTICLE``."""
    path = upload(client, library_id, filename, text)
    body = article_for(path, title, text.strip())
    library.apply({ARTICLE: body.encode("utf-8")}, "compile", f"write {ARTICLE}")
    return path


def wiki_hit(library, fake, text, query="年假"):
    """One Wiki hit of the article of ``library``, at its citation line."""
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, query)] = [
        replay(collection, "references/annual-leave.md", 10, 10, 1, body=text.strip())
    ]
    return collection


def expire(client, library, library_id, path):
    record = next(record for record in library.sources() if record["path"] == path)
    answer = client.post(
        f"/v1/libraries/{library_id}/sources/{record['source_id']}/expire",
        json={"valid_until": "2026-06-30", "reason": "规定废止"},
    )
    assert answer.status_code == 200, answer.text


def multi_search(client, **body):
    response = client.post(SEARCH, json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    served = client.get("/openapi.json").json()["components"]
    jsonschema.validate(answer, {"$ref": "#/components/schemas/SearchResponse", "components": served})
    return answer


def multi_ask(client, **body):
    response = client.post(ASK, json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    schema = {**schemas["Answer"], "properties": {**schemas["Answer"]["properties"]}}
    schema["properties"]["references"] = {"type": "array", "items": schemas["Reference"]}
    schema["properties"]["articles"] = {"type": "array", "items": schemas["ArticleRef"]}
    jsonschema.validate(answer, schema)
    return answer


def run_record(client, kind, run_id):
    path = client.app.state.settings.runtime_dir / "runs" / f"{kind}-{run_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def run_files(client, kind):
    runs = client.app.state.settings.runtime_dir / "runs"
    return sorted(runs.glob(f"{kind}-*.json")) if runs.is_dir() else []


def search_calls(fake):
    return [(call[2], call[8], int(call[4])) for call in fake.only("search")]


# -- two libraries, a source of the same name ----------------------------------------------


def test_cross_library_search_keeps_same_named_sources_apart(env):
    client, fake = env["client"], env["fake"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    o_id, o = make_library(client, "overtime", "加班")
    path_a = add_source(client, a, a_id, "leave.md", LEAVE_A)
    path_b = add_source(client, o, o_id, "leave.md", LEAVE_B)
    assert path_a == path_b  # the same relative path, the same title, in two libraries
    wiki_hit(a, fake, LEAVE_A)
    wiki_hit(o, fake, LEAVE_B)

    answer = multi_search(client, query="年假", library_ids=[a_id, o_id], top_k=2)

    assert answer["queries"] == ["年假"] and answer["fallback"] is False
    assert [hit["library_id"] for hit in answer["hits"]] == [
        str(a.config().get("wiki_id")),
        str(o.config().get("wiki_id")),
    ]
    first, second = answer["hits"]
    for hit, text in ((first, LEAVE_A), (second, LEAVE_B)):
        assert hit["document"]["filename"] == ARTICLE
        assert hit["mapping_status"] == "mapped" and hit["source_count"] == 1
        (ref,) = hit["source_refs"]
        assert ref["library_id"] == hit["library_id"]
        assert ref["path"] == path_a == path_b
        assert ref["text"] == text.strip()
        assert ref["cited_by"] == [{"path": ARTICLE, "key": "k1"}]
    assert first["source_refs"][0]["source_id"] != second["source_refs"][0]["source_id"]
    record = run_record(client, "search", answer["run_id"])
    assert [entry["library_id"] for entry in record["retrieval"]["libraries"]] == [
        str(a.config().get("wiki_id")),
        str(o.config().get("wiki_id")),
    ]


def test_cross_library_ask_keeps_same_named_sources_apart(env):
    client, fake, model = env["client"], env["fake"], env["model"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    o_id, o = make_library(client, "overtime", "加班")
    add_source(client, a, a_id, "leave.md", LEAVE_A)
    add_source(client, o, o_id, "leave.md", LEAVE_B)
    wiki_hit(a, fake, LEAVE_A)
    wiki_hit(o, fake, LEAVE_B)
    model.replies = [answer_json("answered", "全职十天，兼职五天。[E1][E2]")]

    answer = multi_ask(client, question="年假", library_ids=[a_id, o_id])

    assert answer["grounding_status"] == "grounded"
    assert [ref["evidence_id"] for ref in answer["references"]] == ["E1", "E2"]
    assert [ref["library_id"] for ref in answer["references"]] == [
        str(a.config().get("wiki_id")),
        str(o.config().get("wiki_id")),
    ]
    assert [ref["text"] for ref in answer["references"]] == [LEAVE_A.strip(), LEAVE_B.strip()]
    assert [ref["path"] for ref in answer["references"]] == [answer["references"][0]["path"]] * 2
    assert answer["references"][0]["source_id"] != answer["references"][1]["source_id"]
    prompt = model.requests[0].prompt
    assert "[E1] 库：attendance（考勤和休假）。来源：" in prompt
    assert "[E2] 库：overtime（加班）。来源：" in prompt
    record = run_record(client, "ask", answer["run_id"])
    assert [entry["library_id"] for entry in record["retrieval"]["libraries"]] == [
        str(a.config().get("wiki_id")),
        str(o.config().get("wiki_id")),
    ]


# -- an expired source ------------------------------------------------------------------------


def test_cross_library_search_returns_an_expired_source_with_its_status(env):
    client, fake = env["client"], env["fake"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    o_id, o = make_library(client, "overtime", "加班")
    path_a = add_source(client, a, a_id, "leave.md", LEAVE_A)
    add_source(client, o, o_id, "leave.md", LEAVE_B)
    expire(client, a, a_id, path_a)
    wiki_hit(a, fake, LEAVE_A)
    wiki_hit(o, fake, LEAVE_B)

    answer = multi_search(client, query="年假", library_ids=[a_id, o_id])

    assert answer["fallback"] is False
    by_library = {hit["library_id"]: hit for hit in answer["hits"]}
    expired = by_library[str(a.config().get("wiki_id"))]
    current = by_library[str(o.config().get("wiki_id"))]
    assert expired["mapping_status"] == "mapped" and current["mapping_status"] == "mapped"
    assert expired["source_refs"][0]["status"] == "expired"
    assert current["source_refs"][0]["status"] == "current"
    assert expired["source_refs"][0]["text"] == LEAVE_A.strip()


def test_cross_library_ask_reports_an_expired_source_with_its_status(env):
    client, fake, model = env["client"], env["fake"], env["model"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    o_id, o = make_library(client, "overtime", "加班")
    path_a = add_source(client, a, a_id, "leave.md", LEAVE_A)
    add_source(client, o, o_id, "leave.md", LEAVE_B)
    expire(client, a, a_id, path_a)
    wiki_hit(a, fake, LEAVE_A)
    wiki_hit(o, fake, LEAVE_B)
    model.replies = [answer_json("answered", "考勤曾十天，兼职五天。[E1][E2]")]

    answer = multi_ask(client, question="年假", library_ids=[a_id, o_id])

    assert answer["grounding_status"] == "grounded"
    assert [ref["status"] for ref in answer["references"]] == ["expired", "current"]
    prompt = model.requests[0].prompt
    assert "状态：过期，有效到 2026-06-30（含当天），原因：规定废止" in e_header(prompt, "[E1]")
    assert "状态：现行。" in e_header(prompt, "[E2]")


# -- one library unavailable ------------------------------------------------------------------


def test_cross_library_search_refuses_an_archived_library_without_hits(env):
    client, fake = env["client"], env["fake"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    add_source(client, a, a_id, "leave.md", LEAVE_A)
    wiki_hit(a, fake, LEAVE_A)
    archived_id = create_library(client, "archive-me", "归档库")
    archive(client, archived_id)

    response = client.post(SEARCH, json={"query": "年假", "library_ids": [a_id, archived_id]})

    assert response.status_code == 409
    assert response.json()["type"].endswith("library-archived")
    assert search_calls(fake) == []
    assert run_files(client, "search") == []


def test_cross_library_search_skips_a_gone_library_by_name_and_refuses_its_id(env):
    client, fake = env["client"], env["fake"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    add_source(client, a, a_id, "leave.md", LEAVE_A)
    collection = wiki_hit(a, fake, LEAVE_A)
    gone_id = create_library(client, "gone", "暂时用不了")
    gone = client.app.state.hub.path / "topics" / "gone"
    gone.rename(env["tmp_path"] / "moved-away")

    by_name = multi_search(client, query="年假")
    assert [hit["library_id"] for hit in by_name["hits"]] == [str(a.config().get("wiki_id"))]
    assert search_calls(fake) == [(collection, "年假", 5)]

    refused = client.post(SEARCH, json={"query": "年假", "library_ids": [a_id, gone_id]})

    assert refused.status_code == 503
    assert refused.json()["type"].endswith("storage-failure")
    assert refused.json()["detail"].startswith("library-unavailable:")
    assert search_calls(fake) == [(collection, "年假", 5)]
    assert len(run_files(client, "search")) == 1


def test_cross_library_ask_refuses_an_archived_library_before_a_record(env):
    client, fake, model = env["client"], env["fake"], env["model"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    add_source(client, a, a_id, "leave.md", LEAVE_A)
    wiki_hit(a, fake, LEAVE_A)
    archived_id = create_library(client, "archive-me", "归档库")
    archive(client, archived_id)

    response = client.post(ASK, json={"question": "年假", "library_ids": [a_id, archived_id]})

    assert response.status_code == 409
    assert response.json()["type"].endswith("library-archived")
    assert search_calls(fake) == [] and model.requests == []
    assert run_files(client, "ask") == []


def test_cross_library_ask_skips_a_gone_library_by_name_and_refuses_its_id(env):
    client, fake, model = env["client"], env["fake"], env["model"]
    a_id, a = make_library(client, "attendance", "考勤和休假")
    add_source(client, a, a_id, "leave.md", LEAVE_A)
    wiki_hit(a, fake, LEAVE_A)
    gone_id = create_library(client, "gone", "暂时用不了")
    gone = client.app.state.hub.path / "topics" / "gone"
    gone.rename(env["tmp_path"] / "moved-away")
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]

    by_name = multi_ask(client, question="年假")

    assert by_name["grounding_status"] == "grounded"
    assert len(by_name["references"]) == 1
    prompt = model.requests[0].prompt
    assert "库：attendance（考勤和休假）" in prompt and "gone" not in prompt
    record = run_record(client, "ask", by_name["run_id"])
    assert [entry["library_id"] for entry in record["retrieval"]["libraries"]] == [
        str(a.config().get("wiki_id"))
    ]
    searches = search_calls(fake)

    refused = client.post(ASK, json={"question": "年假", "library_ids": [a_id, gone_id]})

    assert refused.status_code == 503
    assert refused.json()["type"].endswith("storage-failure")
    assert refused.json()["detail"].startswith("library-unavailable:")
    assert search_calls(fake) == searches and len(model.requests) == 1
    assert len(run_files(client, "ask")) == 1
