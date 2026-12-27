"""Issue #549: compile once, review through the page and API, then re-read the released evidence."""

import json
from hashlib import sha256

import pytest
from test_admission import created_library, uploaded
from test_admission import network_db as network_db
from test_pages import publish_graph_from_docs
from test_rebuild import TEST_KEY
from test_rebuild import fake_lightrag as fake_lightrag
from test_wiki_review import HEADERS, batch_url, form_for
from test_wiki_review_api import pending, preview, ticket, vote
from test_wiki_sync import live_documents, make_flaky
from test_wiki_visibility import (
    DAY,
    QUOTE,
    SOURCE_BODY,
    AskModel,
    compile_write,
    script_wiki_query,
    search,
    world,
)

from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService

OLD = "OLD549"
NEW = "NEW549"
SECOND_QUOTE = "Violet reflects amber."
SLUGS = ["old", *(f"note-{n}" for n in range(1, 8))]
PATHS = [f"wiki/references/{slug}.md" for slug in SLUGS]


def generate(client, model, key, first, last=None):
    """Only the model's plan and writes are scripted. Submit both compiles to the public route."""
    articles = []
    model.replies = {}
    for n, slug in enumerate(SLUGS if last else SLUGS[:1]):
        raw = last if n == 7 else first
        action = "update" if last and n == 0 else "create"
        articles.append(
            dict(
                slug=slug,
                title=slug,
                category="reference",
                action=action,
                sources=[raw["path"]],
                reason="synthetic trial",
            )
        )
        marker = NEW if last else OLD
        write = json.loads(compile_write(raw["path"], f"{marker}-{n}"))
        write["title"] = slug
        write["relations"][0]["subject"] = f"{marker}-{n}"
        if n == 7:
            write["citations"][0]["quote"] = SECOND_QUOTE
            write["see_also"] = [dict(slug="old", note="shared evidence", back_note="related note")]
        model.replies[f"write:{slug}"] = json.dumps(write)
    model.replies["plan"] = json.dumps(dict(articles=articles, drop=[], not_covered=[]))
    response = client.post(f"/v1/libraries/{key}/wiki/generate", json={"scope": "all"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["status"] == "completed" and report["planned_count"] == len(articles), report
    return report


@pytest.fixture
def batch(tmp_path, monkeypatch, network_db, fake_lightrag):  # noqa: F811
    with world(tmp_path, monkeypatch, network_db) as (client, _, _qmd, model, runtime):
        remote = LightRAGClient(fake_lightrag.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
        index = NetworkIndexService(network_db.runtime_dsn, client.app.state.libraries, remote, runtime)
        service = index.network
        client.app.state.network = NetworkRuntime(service, index)
        key = created_library(client, "batch-trial")["id"]
        library = service.libraries.get(key)
        first = uploaded(client, key, "first.md", SOURCE_BODY)
        (raw,) = search(client, key, QUOTE)["hits"]
        assert raw["layer"] == "raw" and raw["source_refs"][0]["source_id"] == first["id"]
        assert generate(client, model, key, first)["published"] is True
        assert OLD in library.read_bytes(PATHS[0]).decode()
        last = uploaded(client, key, "last.md", f"# Last\n\n{SECOND_QUOTE}\n".encode())
        a, b = (service.create_network(name)["id"] for name in ("alpha", "beta"))
        for network in (a, b):
            service.select_library(network, key)
            assert index.rebuild(network)["status"] == "succeeded"
        before = len(fake_lightrag.inserted)
        report = generate(client, model, key, first, last)
        assert report["published"] is False and len(fake_lightrag.inserted) == before
        change = report["change_id"]
        for member in (a, b):
            (item,) = pending(client, member, type="wiki")
            assert item["change_id"] == change and item["article_count"] == 8
            assert {row["path"]: row["action"] for row in item["articles"]} == {
                path: "update" if n == 0 else "create" for n, path in enumerate(PATHS)
            }
        review = preview(client, a, key, change, path=PATHS[-1]).json()
        (eighth,) = review["articles"]
        assert review["article_count"] == 8 and NEW in eighth["text"]
        (citation,) = eighth["citations"]
        assert (citation["source_id"], citation["version"], citation["quote"]) == (
            last["id"],
            last["version"],
            SECOND_QUOTE,
        )
        yield client, index, key, library, a, b, change, first, last, fake_lightrag


def check_citations(client, query, fake, member, key, articles, first, last, marker):
    for row in articles:
        n = PATHS.index(row["path"])
        script_wiki_query(fake, row)
        answer = query.ask(member, f"{marker}-{n}", today=DAY)
        assert answer["grounding_status"] == "grounded", answer
        (ref,) = answer["references"]
        raw_source, quote = (last, SECOND_QUOTE) if n == 7 else (first, QUOTE)
        assert (ref["path"], ref["source_id"], ref["start_line"], ref["end_line"], ref["text"]) == (
            raw_source["path"],
            raw_source["id"],
            3,
            3,
            quote,
        )
        original = client.get(f"/v1/libraries/{key}/sources/{raw_source['id']}/content")
        assert original.status_code == 200 and original.text.splitlines()[2] == ref["text"]
        assert ref["version"] == raw_source["version"]
        assert ref["content_sha256"] == sha256(original.content).hexdigest()


def test_page_then_api_publishes_eight_and_recovers_one_network(batch):
    client, index, key, library, a, b, change, first, last, fake = batch
    old_head = library.git.head()
    previous = {member: index.status(member) for member in (a, b)}
    count = len(fake.inserted)
    a_url = batch_url(a, key, change)
    last_vote = ticket(client, b)
    assert client.post(a_url, data=form_for(client, a, a_url, "approve"), headers=HEADERS).status_code == 200
    (waiting,) = pending(client, b, type="wiki")
    assert waiting["progress"]["approved"] == [a] and waiting["progress"]["waiting"] == [b]
    assert pending(client, a, type="wiki") == []
    assert library.git.head() == old_head and len(fake.inserted) == count
    assert [row["path"] for row in library.articles()] == PATHS[:1]
    assert search(client, key, OLD)["hits"] and not search(client, key, NEW)["hits"]
    assert b"note-7" not in library.read_bytes(PATHS[0])
    assert NEW not in library.read_bytes("lore/relations.jsonl").decode()
    assert b"note-7" not in library.read_bytes("wiki/references/_index.md")
    assert all(NEW not in doc["text"] for doc in fake.docs.values())
    query = NetworkQueryService(
        index.conninfo, index.libraries, index.lightrag, model=AskModel("Evidence [E1]")
    )
    publish_graph_from_docs(fake)
    for member in (a, b):
        graph = client.get(f"/page/networks/{member}/graph", headers=HEADERS)
        assert graph.status_code == 200 and OLD in graph.text and NEW not in graph.text
        old_articles = [doc for doc in previous[member]["documents"] if doc["kind"] == "wiki"]
        assert [doc["path"] for doc in old_articles] == PATHS[:1]
        check_citations(client, query, fake, member, key, old_articles, first, last, OLD)

    restore = make_flaky(index, a)
    try:
        decision = vote(client, b, last_vote)
    finally:
        restore()
    assert decision.status_code == 200, decision.text
    result = decision.json()
    head = result["publication"]["commit"]
    assert library.git.head() == head and library.history()[1]["commit"] == old_head
    assert {row["path"] for row in library.articles()} == set(PATHS)
    assert not search(client, key, OLD)["hits"] and search(client, key, NEW)["hits"]
    assert NEW in library.read_bytes("lore/relations.jsonl").decode()
    assert b"note-7" in library.read_bytes("wiki/references/_index.md") and b"note-7" in library.read_bytes(
        PATHS[0]
    )
    assert {item["state"] for item in result["index"][a]["items"]} == {"failed"}
    assert {item["state"] for item in result["index"][b]["items"]} == {"unchanged"}
    assert len(fake.inserted) - count == 18
    sent = len(fake.inserted)
    retry = client.post(
        f"/page/networks/{a}/wiki-sync", data={"library_id": key, "change_id": change}, headers=HEADERS
    )
    assert retry.status_code == 200 and "同步失败" not in retry.text
    assert vote(client, b, last_vote).json()["publication"]["commit"] == head
    assert library.git.head() == head and len(fake.inserted) == sent

    outsider = index.network.create_network("unrelated")["id"]
    separate = created_library(client, "outside")["id"]
    uploaded(client, separate, "control.md", b"Outside only: CONTROL549.")
    index.network.select_library(outsider, separate)
    assert index.rebuild(outsider)["status"] == "succeeded"
    assert preview(client, outsider, key, change).status_code == 404
    publish_graph_from_docs(fake)
    for member in (a, b):
        status = index.status(member)
        assert status["generation"] == previous[member]["generation"]
        original_ids = {row["document_id"] for row in previous[member]["documents"] if row["kind"] == "raw"}
        assert len(original_ids) == 2
        assert {row["document_id"] for row in status["documents"] if row["kind"] == "raw"} == original_ids
        live = live_documents(index, member, key)
        assert {row["path"] for row in live} == {*PATHS, "lore/relations.jsonl"}
        assert all(row["status"] == "processed" for row in live)
        paths = {row["file_source"] for row in live}
        assert len([item for item in fake.inserted[count:] if item["file_source"] in paths]) == 9
        graph = client.get(f"/page/networks/{member}/graph", headers=HEADERS)
        assert graph.status_code == 200 and NEW in graph.text and OLD not in graph.text
        articles = [doc for doc in live if doc["kind"] == "wiki"]
        check_citations(client, query, fake, member, key, articles, first, last, NEW)
    outside = client.get(f"/page/networks/{outsider}/graph", headers=HEADERS)
    assert outside.status_code == 200 and "CONTROL549" in outside.text and NEW not in outside.text
    assert {row["library_id"] for row in index.status(outsider)["documents"]} == {separate}
    script_wiki_query(fake, next(doc for doc in live_documents(index, a, key) if doc["kind"] == "wiki"))
    excluded = query.ask(outsider, NEW, today=DAY)
    assert excluded["grounding_status"] == "insufficient_evidence" and not excluded["references"]


def test_last_unlink_releases_locally_without_submitting_to_either_network(batch):
    client, index, key, library, a, b, _, _, _, fake = batch
    before = len(fake.inserted)
    old_head = library.git.head()
    assert index.network.remove_library(a, key)["removed"]
    assert library.git.head() == old_head and not search(client, key, NEW)["hits"]
    assert index.network.remove_library(b, key)["removed"]
    assert library.history()[1]["commit"] == old_head and search(client, key, NEW)["hits"]
    assert {row["path"] for row in library.articles()} == set(PATHS)
    assert len(fake.inserted) == before


@pytest.mark.parametrize("expire_old", [False, True], ids=["valid-old", "expired-old"])
def test_api_then_page_rejection_preserves_only_valid_old_evidence(batch, expire_old):
    client, _, key, library, a, b, change, first, _, fake = batch
    before = len(fake.inserted)
    assert vote(client, a, ticket(client, a)).json()["progress"]["waiting"] == [b]
    if expire_old:
        expire = client.post(f"/v1/libraries/{key}/sources/{first['id']}/expire", json={})
        assert expire.status_code == 200 and not search(client, key, OLD)["hits"]
    url = batch_url(b, key, change)
    form = form_for(client, b, url, "reject")
    old_head = library.git.head()
    denied = client.post(url, data={**form, "reason": "synthetic rejection"}, headers=HEADERS)
    assert denied.status_code == 200 and "synthetic rejection" in denied.text
    result = preview(client, a, key, change).json()
    assert (
        result["progress"]["status"] == "rejected" and result["progress"]["reason"] == "synthetic rejection"
    )
    assert not result["published"] and library.git.head() == old_head and len(fake.inserted) == before
    assert [row["path"] for row in library.articles()] == PATHS[:1]
    assert bool(search(client, key, OLD)["hits"]) == (not expire_old)
    assert not search(client, key, NEW)["hits"]


def test_one_expired_citation_stops_all_eight(batch):
    client, _, key, library, a, b, change, _, last, fake = batch
    before = len(fake.inserted)
    a_vote, b_vote = ticket(client, a), ticket(client, b)
    assert vote(client, a, a_vote).json()["progress"]["waiting"] == [b]
    expire = client.post(f"/v1/libraries/{key}/sources/{last['id']}/expire", json={})
    assert expire.status_code == 200, expire.text
    head = library.git.head()
    assert vote(client, b, b_vote).status_code == 409
    assert not preview(client, a, key, change).json()["published"] and library.git.head() == head
    assert [row["path"] for row in library.articles()] == PATHS[:1]
    assert search(client, key, OLD)["hits"] and not search(client, key, NEW)["hits"]
    assert len(fake.inserted) == before
