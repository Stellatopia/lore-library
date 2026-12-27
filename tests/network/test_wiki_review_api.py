"""Read-only Wiki review using real memberships, synthetic files, and no browser identity."""

from uuid import uuid4

import jsonschema
from test_admission import created_library, uploaded
from test_admission import files as files
from test_admission import network_db as network_db
from test_wiki_sync import fake_lightrag as fake_lightrag
from test_wiki_sync import make_flaky
from test_wiki_sync import world as sync_world  # noqa: F401
from test_wiki_visibility import ARTICLE, CAND, OLD, compile_candidate, search, seed, world
from test_wiki_votes import proposal as proposal

from files.test_contract import MERGED, deref, response_schema
from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.wiki_candidates import WikiCandidates


def pending(client, member, **params):
    response = client.get(f"/v1/networks/{member}/pending", params=params)
    assert "cookie" not in response.request.headers
    assert response.status_code == 200, response.text
    return response.json()["items"]


def preview(client, member, library, version, **params):
    result = client.get(f"/v1/networks/{member}/libraries/{library}/wiki-changes/{version}", params=params)
    assert "cookie" not in result.request.headers
    return result


def test_each_network_gets_one_whole_batch_and_keeps_its_original_queue(files, proposal):  # noqa: F811
    service, store, a, b, key, change = proposal
    files.app.state.network = NetworkRuntime(service, None)
    uploaded(files, key, "separate.md", b"A separate pending original.")
    original = service.list_pending(a)[0]
    expected = [{k: original[k] for k in ("library_id", "source_id", "version", "filename")}]
    for member in (a, b):
        assert pending(files, member) == pending(files, member, type="source") == expected
        (item,) = pending(files, member, type="wiki")
        assert (item["type"], item["library_id"], item["change_id"], item["version"]) == (
            "wiki",
            key,
            change,
            change,
        )
        assert item["article_count"] == 8
        assert [(row["path"], row["action"]) for row in item["articles"]] == [(p, "create") for p in PATHS]
        assert set(item["progress"]["waiting"]) == {a, b} and item["progress"]["approved"] == []
        assert item["selected_at"] == service.list_libraries(member)[0]["selected_at"]
        assert all(
            "text" not in row and "before" not in row and "citations" not in row for row in item["articles"]
        )
        assert "Jade moves" not in str(item) and "Jade orbits Amber." not in str(item)
    assert files.get(f"/v1/networks/{a}/pending", params={"type": "typo"}).status_code == 422
    complete = preview(files, a, key, change)
    assert complete.status_code == 200 and len(complete.json()["articles"]) == 8
    detail = preview(files, a, key, change, path=PATHS[0]).json()
    (row,) = detail["articles"]
    assert detail["article_count"] == 8 and "Jade moves" in row["text"] and row["before"] is None
    (citation,) = row["citations"]
    assert citation["path"] == RAW and citation["quote"] == "Jade orbits Amber."
    src = store.current(change)["sources"][RAW]
    assert (citation["source_id"], citation["version"]) == (src["source_id"], src["version"])
    evidence = files.get(
        f"/v1/libraries/{key}/sources/{src['source_id']}/content",
        params={"start_line": citation["start_line"], "end_line": citation["end_line"]},
    )
    assert evidence.status_code == 200 and citation["quote"] in evidence.text
    assert not store.current(change).get("approvals")
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    assert pending(files, a, type="wiki") == []
    (waiting,) = pending(files, b, type="wiki")
    assert waiting["progress"]["approved"] == [a] and waiting["progress"]["waiting"] == [b]
    assert preview(files, a, key, change).status_code == 200
    service.reject_wiki(b, key, change, "needs more evidence", runtime_dir=store.runtime_dir)
    assert pending(files, b, type="wiki") == []
    assert preview(files, a, key, change).json()["progress"]["reason"] == "needs more evidence"
    assert pending(files, a) == expected and not store.library.articles()


def test_review_requires_current_membership_and_exact_library_and_version(files, proposal, monkeypatch):  # noqa: F811
    service, store, a, b, key, change = proposal
    files.app.state.network = NetworkRuntime(service, None)
    other = created_library(files, "other")["id"]
    library = service.libraries.get(other)
    library.apply({RAW: DATA, PATHS[0]: article("Other published")}, "compile", "Synthetic baseline")
    service.select_library(a, other)
    other_store = WikiCandidates(store.runtime_dir, library)
    other_change = other_store.register(
        {PATHS[0]: None, PATHS[1]: article("Other candidate")}, baseline(library)
    )
    assert {row["library_id"] for row in pending(files, a, type="wiki")} == {key, other}
    assert len(pending(files, b, type="wiki")) == 1
    removed = preview(files, a, other, other_change["change_id"], path=PATHS[0]).json()["articles"][0]
    assert (
        removed["action"] == "remove" and removed["text"] is None and "Other published" in removed["before"]
    )
    outsider = service.create_network("outsider")["id"]
    for response in (
        preview(files, a, other, change),
        preview(files, b, other, other_change["change_id"]),
        preview(files, outsider, key, change),
        preview(files, a, key, str(uuid4())),
        preview(files, a, key, change, path="../raw"),
    ):
        assert response.status_code == 404 and "Jade moves" not in response.text
    # Membership can disappear after the route found the selected library but before it reads the candidate.
    list_libraries = service.list_libraries

    def leave_after_listing(member):
        rows = list_libraries(member)
        assert service.remove_library(member, key)["removed"]
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(service, "list_libraries", leave_after_listing)
        assert preview(files, a, key, change).status_code == 404
    assert preview(files, a, key, change).status_code == 404
    assert [item["library_id"] for item in pending(files, a, type="wiki")] == [other]
    revised = store.register({PATHS[0]: article("New version")}, baseline(store.library))
    assert preview(files, b, key, change).status_code == 404
    new_version = revised["change_id"]
    assert preview(files, b, key, new_version).status_code == 200
    assert service.approve_wiki(b, key, new_version, runtime_dir=store.runtime_dir)["ready"]
    assert pending(files, b, type="wiki") == []
    ready = preview(files, b, key, new_version).json()
    assert ready["progress"]["status"] == "approved" and not ready["published"]
    assert not store.library.articles()
    service.publish_wiki(key, new_version, runtime_dir=store.runtime_dir)
    assert preview(files, b, key, new_version).json()["published"]
    assert pending(files, b, type="wiki") == []


def test_only_the_management_preview_serves_unpublished_text(tmp_path, monkeypatch, network_db):  # noqa: F811
    with world(tmp_path, monkeypatch, network_db) as (client, service, _, model, _runtime):
        a, _b, key, record, _library = seed(client, service, "raw/articles/2026-12-24-first.md")
        change = compile_candidate(client, model, key, record["path"])
        management = preview(client, a, key, change, path=ARTICLE)
        assert management.status_code == 200
        (row,) = management.json()["articles"]
        assert row["action"] == "update" and OLD in row["before"] and CAND in row["text"]
        assert CAND not in str(pending(client, a, type="wiki"))
        formal = client.get(f"/v1/libraries/{key}/wiki/old.md")
        assert formal.status_code == 200 and OLD in formal.text and CAND not in formal.text
        assert CAND not in client.get(f"/v1/libraries/{key}/wiki").text
        assert search(client, key, CAND)["hits"] == [] and search(client, key, OLD)["hits"]


def ticket(client, network):
    (item,) = pending(client, network, type="wiki")
    return {k: item[k] for k in ("type", "library_id", "change_id", "version", "selected_at")}


def vote(client, member, data, action="approve", **options):
    response = client.post(f"/v1/networks/{member}/{action}", json=data, **options)
    assert "cookie" not in response.request.headers
    if response.status_code == 200:
        op = MERGED["paths"]["/v1/networks/{network_id}/" + action]["post"]
        jsonschema.validate(data, deref(op["requestBody"]["content"]["application/json"]["schema"]))
        jsonschema.validate(response.json(), response_schema(op, 200))
    return response


def test_final_api_vote_publishes_and_indexes_once(sync_world):  # noqa: F811
    client, _index, _service, store, fake, a, b, key, library = sync_world
    change = store.register(dict.fromkeys(PATHS[:2], article()), baseline(library))["change_id"]
    first, last = ticket(client, a), ticket(client, b)
    head, count = library.git.head(), len(fake.inserted)
    response = vote(client, a, first)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting["type"] == "wiki" and waiting["library_id"] == key
    assert waiting["change_id"] == waiting["version"] == change
    assert waiting["progress"]["approved"] == [a] and waiting["progress"]["waiting"] == [b]
    assert waiting["publication"] is None and waiting["index"] == {}
    assert vote(client, a, first).json() == waiting
    assert library.git.head() == head and len(fake.inserted) == count
    final = vote(client, b, last)
    assert final.status_code == 200, final.text
    released = final.json()
    assert released["progress"]["status"] == "approved" and set(released["progress"]["approved"]) == {a, b}
    assert released["publication"] == store.current(change)["published"]
    assert library.git.head() == released["publication"]["commit"] != head
    assert len(fake.inserted) == count + 6  # two articles and one relations document, on each network
    for network in (a, b):
        items = released["index"][network]["items"]
        assert {item["path"] for item in items} == {*PATHS[:2], "lore/relations.jsonl"}
        assert {item["state"] for item in items} == {"unchanged"}
    assert vote(client, b, last).json() == released
    assert library.git.head() == released["publication"]["commit"] and len(fake.inserted) == count + 6


def test_invalid_batch_votes_change_neither_votes_nor_content(files, proposal):  # noqa: F811
    service, store, a, b, key, change = proposal
    files.app.state.network = NetworkRuntime(service, None)
    original = ticket(files, a)
    before, head = store.current(change), store.library.git.head()
    other = created_library(files, "other")["id"]
    service.select_library(a, other)
    for action in ("approve", "reject"):
        data = original if action == "approve" else original | {"reason": "Needs evidence"}
        for field in ("type", "library_id", "change_id", "version", "selected_at"):
            assert vote(files, a, {k: v for k, v in data.items() if k != field}, action).status_code == 422
        for extra in (
            {"path": PATHS[0]},
            {"articles": list(PATHS[:2])},
            {"source_id": change},
            {"version": 1},
            {"selected_at": None},
            {"type": "source"},
        ):
            assert vote(files, a, data | extra, action).status_code == 422
        assert vote(files, a, data, action, params={"path": PATHS[0]}).status_code == 422
        assert vote(files, a, data | {"version": str(uuid4())}, action).status_code == 409
        assert vote(files, a, data | {"library_id": other}, action).status_code == 409
    for reason in (None, "", "   ", "x" * 1001):
        assert vote(files, a, original | {"reason": reason}, "reject").status_code == 422
    assert vote(files, a, original, "reject").status_code == 422
    assert store.current(change) == before and store.library.git.head() == head
    service.remove_library(a, key)
    assert vote(files, a, original).status_code == 404
    service.select_library(a, key)
    assert vote(files, a, original).status_code == 409
    assert pending(files, a, type="wiki")[0]["progress"]["waiting"] == sorted([a, b])
    assert store.current(change) == before and store.library.git.head() == head


def test_api_rejection_keeps_first_reason_and_published_text(files, proposal):  # noqa: F811
    service, store, a, b, _key, old_change = proposal
    files.app.state.network = NetworkRuntime(service, None)
    store.library.apply({PATHS[0]: article("Old text")}, "compile", "Published baseline")
    change = store.register({PATHS[0]: article("New text")}, baseline(store.library))["change_id"]
    head = store.library.git.head()
    ticket_a, ticket_b = ticket(files, a), ticket(files, b)
    assert vote(files, a, ticket_a | {"change_id": old_change, "version": old_change}).status_code == 409
    assert vote(files, a, ticket_a).json()["progress"]["waiting"] == [b]
    response = vote(files, b, ticket_b | {"reason": "  请补引文  "}, "reject")
    assert response.status_code == 200, response.text
    rejected = response.json()
    assert rejected["progress"] == dict(
        status="rejected", approved=[a], waiting=[], rejected_by=b, reason="请补引文"
    )
    assert rejected["publication"] is None and rejected["index"] == {}
    assert vote(files, b, ticket_b | {"reason": "替换"}, "reject").json() == rejected
    assert vote(files, b, ticket_b).status_code == 409
    assert store.current(change)["reason"] == "请补引文" and store.library.git.head() == head
    assert store.library.read_bytes(PATHS[0]) == article("Old text")
    formal = files.get(f"/v1/libraries/{ticket_a['library_id']}/wiki/{PATHS[0].split('/')[-1]}")
    assert formal.status_code == 200 and "Old text" in formal.text and "New text" not in formal.text


def test_api_retries_publication_after_votes_committed(files, proposal):  # noqa: F811
    service, store, a, b, key, change = proposal
    files.app.state.network = NetworkRuntime(service, None)
    a_vote, b_vote = ticket(files, a), ticket(files, b)
    assert vote(files, a, a_vote).json()["progress"]["waiting"] == [b]
    # Simulate a request ending after its vote committed, before the publisher runs.
    assert service.approve_wiki(
        b, key, change, runtime_dir=store.runtime_dir, selected_at=b_vote["selected_at"]
    )["ready"]
    assert not store.current(change).get("published")
    response = vote(files, b, b_vote)
    assert (
        response.status_code == 200 and response.json()["publication"]["commit"] == store.library.git.head()
    )
    assert response.json()["index"] == {member: {"state": "unavailable", "items": []} for member in (a, b)}
    assert vote(files, b, b_vote).json() == response.json()


def test_release_reports_one_failed_index_and_keeps_the_other(sync_world):  # noqa: F811
    client, index, _service, store, fake, a, b, _key, library = sync_world
    store.register({PATHS[0]: article()}, baseline(library))
    first, last = ticket(client, a), ticket(client, b)
    assert vote(client, a, first).json()["progress"]["waiting"] == [b]
    restore = make_flaky(index, a)
    try:
        result = vote(client, b, last)
    finally:
        restore()
    assert result.status_code == 200, result.text
    body = result.json()
    assert library.git.head() == body["publication"]["commit"]
    assert {row["state"] for row in body["index"][a]["items"]} == {"failed"}
    assert {row["state"] for row in body["index"][b]["items"]} == {"unchanged"}
    count = len(fake.inserted)
    assert vote(client, b, last).json() == body
    assert len(fake.inserted) == count
