"""Read-only Wiki review using real memberships, synthetic files, and no browser identity."""

from uuid import uuid4

from test_admission import created_library, uploaded
from test_admission import files as files
from test_admission import network_db as network_db
from test_wiki_visibility import ARTICLE, CAND, OLD, compile_candidate, search, seed, world
from test_wiki_votes import proposal as proposal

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
