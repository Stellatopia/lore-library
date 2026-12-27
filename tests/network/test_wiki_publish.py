"""The check immediately before a whole Wiki publication, and the publication itself."""

import json
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
from unittest.mock import patch

import psycopg
import pytest
from test_admission import (
    SOURCE_EXPIRE,
    CompileScript,
    attach_network,
    compile_plan,
    compile_write,
    created_library,
    uploaded,
)
from test_admission import files as files
from test_admission import network_db as network_db
from test_wiki_votes import proposal as proposal

from files.test_wiki_candidates import DATA, PATHS, RAW, RELATIONS, article, baseline
from lore_library import wiki_candidates
from lore_library.files_index import marks_of
from lore_library.library_disk import LibraryError, raw_file
from lore_library.network.service import NetworkError
from lore_library.wiki_candidates import WikiCandidates


def approve(proposal):
    service, store, a, b, key, change = proposal
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    last = service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir)
    assert last["ready"]
    return last["selected_at"]


def see_also(text, lines):
    return text + b"\n## See Also\n\n" + "".join(f"{line}\n" for line in lines).encode()


def relation_rows(library):
    data = library.read_bytes(RELATIONS).decode()
    return [json.loads(line) for line in data.splitlines() if line]


def test_publication_commits_whole_batch_once_after_the_completed_vote(proposal):
    service, store, a, b, key, change = proposal
    library = store.library
    head = library.git.head()
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError, match="wiki-votes-pending"):
        service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert library.git.head() == head and not library.articles() and store.pending(change)
    assert service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir)["ready"]
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert published["commit"] == library.git.head()
    assert library.history()[0]["commit"] == published["commit"]
    assert library.history()[1]["commit"] == head  # exactly one commit for the whole batch
    assert sorted(published["approved"]) == sorted([a, b])
    assert sorted(row["path"] for row in library.articles()) == sorted(PATHS)
    rows = relation_rows(library)
    assert {row["article"] for row in rows if row["kind"] == "article-cites-source"} == set(PATHS)
    assert any(row["kind"] == "concept-relation" and row["verb"] == "orbits" for row in rows)
    saved = store.preview(change)
    assert saved["published"]["commit"] == published["commit"]
    assert sorted(saved["approvals"]) == sorted([a, b])
    assert store.pending() is None and store.pending(change) is None
    assert service.publish_wiki(key, change, runtime_dir=store.runtime_dir) == published
    assert library.git.head() == published["commit"]
    assert not service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir)["ready"]


def test_publication_links_the_batch_back_into_itself_and_held_articles(proposal):
    service, store, a, b, key, _ = proposal
    library = store.library
    held = PATHS[0]
    library.apply({held: article("Held")}, "compile", "a held article")
    naming = see_also(
        article("Names others"),
        [
            "- [[orbit-1|Orbit]] ([Orbit](../topics/orbit-1.md))",
            "- [[orbit-0|Orbit]] ([Orbit](../topics/orbit-0.md))",
        ],
    )
    changes = dict.fromkeys(PATHS, article())
    changes[held] = article("Held")  # unchanged: the held article stays out of the batch
    changes[PATHS[2]] = naming
    batch = store.register(changes, baseline(library))
    assert [item["path"] for item in batch["items"]] == PATHS[1:]
    members = approve((service, store, a, b, key, batch["change_id"]))
    service.publish_wiki(key, batch["change_id"], runtime_dir=store.runtime_dir, selected_at=members)
    back = "- [[orbit-2|Orbit]] ([Orbit](../topics/orbit-2.md))"
    assert back in library.read_bytes(PATHS[1]).decode()  # another article of the batch
    assert back in library.read_bytes(held).decode()  # an article the library already held
    assert library.read_bytes(PATHS[2]) == naming  # the reviewed text itself is untouched
    rows = relation_rows(library)
    # the named articles name the origin back, so their own lines add rows too
    assert {row["target"] for row in rows if row["kind"] == "article-see-also"} == {held, PATHS[1], PATHS[2]}


def test_failed_publication_leaves_no_partial_state_and_retries_into_one_commit(proposal):
    service, store, a, b, key, change = proposal
    library = store.library
    head = library.git.head()
    members = approve(proposal)
    with patch.object(library, "apply", side_effect=LibraryError("io-failure", "disk gone")):
        with pytest.raises(NetworkError):
            service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    assert library.git.head() == head and not library.articles()
    assert store.pending(change)["change_id"] == change  # the votes and the batch survive
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    assert published["commit"] == library.git.head()
    assert library.history()[1]["commit"] == head  # the retry committed once, not twice


def test_a_released_removal_takes_the_article_and_its_derived_items_out(proposal):
    service, store, a, b, key, _ = proposal
    library = store.library
    linking, dropped = PATHS[0], PATHS[1]
    linked = see_also(article("Kept"), ["- [[orbit-1|Orbit]] ([Orbit](../topics/orbit-1.md))"])
    library.apply({linking: linked, dropped: article("Drop")}, "compile", "two held articles")
    changes = dict.fromkeys(PATHS, article())
    changes[linking] = linked  # unchanged here; its link to the dropped article goes at release
    changes[dropped] = None
    batch = store.register(changes, baseline(library))
    assert [item["action"] for item in batch["items"]] == ["remove", *(["create"] * 6)]
    members = approve((service, store, a, b, key, batch["change_id"]))
    service.publish_wiki(key, batch["change_id"], runtime_dir=store.runtime_dir, selected_at=members)
    with pytest.raises(LibraryError):
        library.read_bytes(dropped)
    kept = library.read_bytes(linking).decode()
    assert "orbit-1" not in kept and "## See Also" not in kept
    rows = relation_rows(library)
    assert "orbit-1" not in json.dumps(rows)
    assert linking in {row["article"] for row in rows if row["kind"] == "article-cites-source"}


def test_a_record_failure_after_the_commit_is_repaired_by_the_next_call(proposal):
    service, store, a, b, key, change = proposal
    library = store.library
    members = approve(proposal)
    with patch.object(WikiCandidates, "record_publication", side_effect=OSError("record lost")):
        published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    assert published["commit"] == library.git.head()  # the release itself stands
    assert store.preview(change).get("published") is None  # only the record save was lost
    again = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    assert again == published  # nothing is published twice
    assert library.git.head() == published["commit"]
    assert store.preview(change)["published"]["commit"] == published["commit"]


def test_a_published_batch_is_frozen_against_a_late_veto(proposal):
    service, store, a, b, key, change = proposal
    members = approve(proposal)
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    saved = store.preview(change)
    late = service.create_network("gamma")["id"]
    service.select_library(late, key)
    with pytest.raises(NetworkError):
        service.reject_wiki(late, key, change, "joined too late", runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError):
        service.approve_wiki(late, key, change, runtime_dir=store.runtime_dir)
    frozen = store.preview(change)
    assert frozen == saved and frozen["reason"] is None
    assert frozen["published"]["commit"] == published["commit"]
    progress = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)
    assert progress["status"] == "approved" and sorted(progress["approved"]) == sorted([a, b])


def test_a_lost_history_copy_is_backfilled_by_the_next_call(proposal, monkeypatch):
    service, store, a, b, key, change = proposal
    library = store.library
    members = approve(proposal)
    real_save = wiki_candidates._save

    def lose_history(directory, name, data):
        if name == f"{change}.json":
            raise OSError("history lost")
        real_save(directory, name, data)

    monkeypatch.setattr("lore_library.wiki_candidates._save", lose_history)
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    assert published["commit"] == library.git.head()
    monkeypatch.undo()
    assert store.preview(change)["published"]["commit"] == published["commit"]
    assert service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members) == published
    second = store.register({PATHS[0]: article("Again")}, baseline(library))["change_id"]
    assert second != change  # the current record has moved on to another batch
    assert store.preview(change)["published"]["commit"] == published["commit"]


def test_a_compile_commit_quoting_the_release_is_not_claimed(proposal):
    service, store, a, key, change = (proposal[0], proposal[1], proposal[2], proposal[4], proposal[5])
    library = store.library
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    extra, data = raw_file("unrelated.md", b"Unrelated evidence.\n", ingested="2026-01-02")
    library.apply({extra: data}, "compile", f"wiki release {change}: 引用了发布的一句话")
    with pytest.raises(NetworkError, match="wiki-votes-pending"):
        service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert not library.articles()


def lose_history_once(change, real_save):
    """A history copy that fails exactly once, as a transient fault would."""
    spent = []

    def save(directory, name, data):
        if name == f"{change}.json" and not spent:
            spent.append(1)
            raise OSError("history lost once")
        real_save(directory, name, data)

    return save


def test_the_next_batch_keeps_the_released_snapshot_readable(proposal, monkeypatch):
    service, store, a, b, key, change = proposal
    library = store.library
    members = approve(proposal)
    monkeypatch.setattr(
        "lore_library.wiki_candidates._save", lose_history_once(change, wiki_candidates._save)
    )
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    assert published["commit"] == library.git.head()
    monkeypatch.undo()
    # the user does not retry the publication and registers the next batch directly
    second = store.register({PATHS[0]: article("Next")}, baseline(library))["change_id"]
    assert second != change
    assert store.preview(change)["published"]["commit"] == published["commit"]


def test_a_failed_snapshot_copy_keeps_the_record_until_the_register_retries(proposal, monkeypatch):
    service, store, a, b, key, change = proposal
    library = store.library
    members = approve(proposal)
    monkeypatch.setattr(
        "lore_library.wiki_candidates._save", lose_history_once(change, wiki_candidates._save)
    )
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    monkeypatch.undo()
    real_save = wiki_candidates._save

    def lose_copy(directory, name, data):
        if name == f"{change}.json":
            raise OSError("copy keeps failing")
        real_save(directory, name, data)

    monkeypatch.setattr("lore_library.wiki_candidates._save", lose_copy)
    saved = store.preview(change)
    with pytest.raises(OSError):
        store.register({PATHS[0]: article("Next")}, baseline(library))
    assert store.preview(change) == saved  # the original record stands and stays retryable
    progress = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)
    assert progress["status"] == "approved"  # no vote changed
    assert library.git.head() == published["commit"]  # nothing was published twice
    monkeypatch.undo()
    store.register({PATHS[0]: article("Next")}, baseline(library))  # the retry goes through
    assert store.preview(change)["published"]["commit"] == published["commit"]


def test_remove_mutual_released_pair_stays_out_of_the_library(proposal):
    service, store, a, b, key, _ = proposal
    library = store.library
    naming = see_also(article("First"), ["- [[orbit-1|Orbit]] ([Orbit](../topics/orbit-1.md))"])
    changes = {PATHS[0]: naming, PATHS[1]: article()}
    first = store.register(changes, baseline(library))["change_id"]
    members = approve((service, store, a, b, key, first))
    service.publish_wiki(key, first, runtime_dir=store.runtime_dir, selected_at=members)
    assert "[[orbit-0|" in library.read_bytes(PATHS[1]).decode()  # the product linked the pair back
    second = {**dict.fromkeys(PATHS[2:], article()), PATHS[0]: None, PATHS[1]: None}
    batch = store.register(second, baseline(library))
    assert [item["action"] for item in batch["items"]] == ["remove", "remove", *(["create"] * 6)]
    members = approve((service, store, a, b, key, batch["change_id"]))
    service.publish_wiki(key, batch["change_id"], runtime_dir=store.runtime_dir, selected_at=members)
    assert sorted(row["path"] for row in library.articles()) == sorted(PATHS[2:])
    rows = relation_rows(library)
    assert {row["article"] for row in rows if row["kind"] == "article-cites-source"} == set(PATHS[2:])
    assert "orbit-0" not in json.dumps(rows) and "orbit-1" not in json.dumps(rows)


def test_a_pending_or_rejected_batch_leaves_the_released_articles_serving(proposal):
    service, store, a, b, key, change = proposal
    library = store.library
    members = approve(proposal)
    first = service.publish_wiki(key, change, runtime_dir=store.runtime_dir, selected_at=members)
    old = library.read_bytes(PATHS[0])
    changes = dict.fromkeys(PATHS, article(line=2))
    second = store.register(changes, baseline(library))["change_id"]
    assert second != change
    service.approve_wiki(a, key, second, runtime_dir=store.runtime_dir)
    service.approve_wiki(b, key, second, runtime_dir=store.runtime_dir)
    library.apply({RAW: DATA + b"More.\n"}, "update", "the evidence moved elsewhere")
    with pytest.raises(NetworkError, match="version-changed"):
        service.publish_wiki(key, second, runtime_dir=store.runtime_dir)
    assert library.read_bytes(PATHS[0]) == old
    base = baseline(library)
    third = store.register(dict.fromkeys(PATHS, article("Once more")), base)["change_id"]
    service.approve_wiki(a, key, third, runtime_dir=store.runtime_dir)
    service.reject_wiki(b, key, third, "晚了一步", runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError, match="wiki-rejected"):
        service.publish_wiki(key, third, runtime_dir=store.runtime_dir)
    assert sorted(row["path"] for row in library.articles()) == sorted(PATHS)
    assert store.preview(change)["published"]["commit"] == first["commit"]


@contextmanager
def checked(proposal, members):
    service, store, _, _, key, change = proposal
    library = store.library

    def state():
        files = {
            path: path.read_bytes()
            for root in (library.path / "wiki", library.path / "lore", store.runtime_dir / "wiki-candidates")
            for path in root.rglob("*")
            if path.is_file()
        }
        return library.git.head(), marks_of(library.git, "wiki"), files, store.pending()

    before = state()
    try:
        guard = service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=store.runtime_dir)
        with patch.object(library, "apply", side_effect=AssertionError("unexpected write")), guard as batch:
            assert batch == before[-1] and len(batch["items"]) == 8
            yield batch
    finally:
        assert state() == before


def test_precondition_accepts_actual_compile_then_detects_an_unsynced_edit(files, network_db):
    network_db.migrate()
    service = attach_network(files, network_db)
    key = created_library(files, "personal")["id"]
    path = uploaded(files, key, "first.md", b"# First\n\nalpha1 appears here.\n")["path"]
    a, b = [service.create_network(name)["id"] for name in ("alpha", "beta")]
    for net in (a, b):
        service.select_library(net, key)
    files.app.state.model = CompileScript(
        {"plan": compile_plan([path]), "write:first-note": compile_write([path])}
    )
    library = service.libraries.get(key)
    store = WikiCandidates(files.app.state.runtime_dir, library)
    report = files.post(f"/v1/libraries/{key}/wiki/generate", json={}).json()
    change = report["change_id"]
    assert change and not report["published"]
    members = approve((service, store, a, b, key, change))
    head = library.git.head()
    with service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=store.runtime_dir) as batch:
        assert batch == store.pending(change) and len(batch["items"]) == 1
    original = library.path / path
    original.write_bytes(original.read_bytes().replace(b"# First", b"# Other"))
    with pytest.raises(NetworkError, match="version-changed"):
        with service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=store.runtime_dir):
            pytest.fail("the working copy changed after approval")
    assert library.git.head() == head and not library.articles()


def test_precondition_all_eight_or_none_on_repeat_after_membership_changes(proposal):
    service, store, _, b, key, change = proposal
    members = approve(proposal)
    with checked(proposal, members) as batch:
        assert [item["path"] for item in batch["items"]] == PATHS
    assert service.remove_library(b, key)["removed"]
    with pytest.raises(NetworkError, match="version-changed"), checked(proposal, members):
        pytest.fail("a departed member changed the scope of this release")
    service.select_library(b, key)
    current = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)
    assert current["waiting"] == [b]
    with pytest.raises(NetworkError, match="wiki-votes-pending"), checked(proposal, current["selected_at"]):
        pytest.fail("the old vote cannot cover re-selection")
    assert service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir)["ready"]
    with checked(proposal, current["selected_at"]):
        assert not store.library.articles()


def test_precondition_old_version_missing_vote_and_rejection_are_distinct(proposal):
    service, store, a, b, key, _ = proposal
    members = approve(proposal)
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[-1]] = article("New proposal")
    new = store.register(changes, baseline(store.library))["change_id"]
    with pytest.raises(NetworkError, match="version-changed"), checked(proposal, members):
        pytest.fail("the old version is no longer current")
    revised = service, store, a, b, key, new
    service.approve_wiki(a, key, new, runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError, match="wiki-votes-pending"), checked(revised, members):
        pytest.fail("the other network only approved the previous version")
    service.reject_wiki(b, key, new, "wrong orbit", runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError, match="wiki-rejected"), checked(revised, members):
        pytest.fail("rejected batch")


@pytest.mark.parametrize("changed", ["create", "update", "remove", "missing", "readd", "revoked"])
def test_precondition_one_conflict_blocks_mixed_batch(proposal, changed, files):
    service, store, a, b, key, _ = proposal
    library = store.library
    update, remove, create = PATHS[:3]
    library.apply({update: article("Old"), remove: article("Drop"), RELATIONS: b"[]\n"}, "compile", "old")
    changes = dict.fromkeys(PATHS, article())
    changes[remove] = None
    change = store.register(changes, baseline(library))["change_id"]
    mixed = service, store, a, b, key, change
    members = approve(mixed)
    with checked(mixed, members) as batch:
        assert [i["action"] for i in batch["items"]] == ["update", "remove", *(["create"] * 6)]
    if changed == "revoked":
        source = batch["sources"][RAW]
        # The effective approval refuses the rejection (issue #509): nothing changes.
        with pytest.raises(NetworkError, match="source-approved"):
            service.reject(a, key, source["source_id"], source["version"], "withdrawn")
        assert store.library.record(source["source_id"])["status"] == "current"
        assert service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["status"] == "approved"
        # The existing expiry entry is the way to withdraw the evidence for real.
        expired = files.post(SOURCE_EXPIRE.format(library_id=key, source_id=source["source_id"]), json={})
        assert expired.status_code == 200, expired.text
        assert store.library.record(source["source_id"])["status"] == "expired"
    elif changed == "readd":
        library.apply({RAW: None}, "update", "delete")
        library.apply({RAW: DATA}, "upload", "same bytes")
    elif changed == "missing":
        library.apply({remove: None}, "update", "removed elsewhere")
    else:
        path = {"create": create, "update": update, "remove": remove}[changed]
        library.apply({path: article("Concurrent")}, "compile", "conflict")
    assert service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["status"] == "approved"
    with pytest.raises(NetworkError, match="version-changed"), checked(mixed, members):
        pytest.fail("no subset can pass")
    if changed == "revoked":
        # The expiry entry marked the two pre-existing articles; nothing of the batch released.
        rows = relation_rows(library)
        assert rows
        assert {row["article"] for row in rows} == {update, remove}
        for row in rows:
            if row["kind"] == "concept-relation":
                assert row["evidence"]
                assert all(evidence["source_status"] == "expired" for evidence in row["evidence"])
            else:
                assert row["source_status"] == "expired"
    else:
        assert library.read_bytes(RELATIONS) == b"[]\n"


@pytest.mark.parametrize("change", ["expired", "edited", "deleted"])
def test_precondition_only_eighth_article_depends_on_changed_original(proposal, monkeypatch, change):
    service, store, a, b, key, _ = proposal
    library = store.library
    extra, data = raw_file(
        "other.md",
        b"Jade orbits Amber. Background.\n",
        ingested="2026-01-02",
        lore={"lore_valid_until": "2026-12-31"},
    )
    library.apply({extra: data}, "upload", "independent evidence")
    for network in (a, b):
        (mapping,) = service.refresh(network, key)
        service.approve(network, key, mapping["source_id"], mapping["version"])
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[-1]] = article().replace(RAW.encode(), extra.encode())
    base = {**baseline(library), extra: sha256(data).hexdigest()}
    mixed = service, store, a, b, key, store.register(changes, base)["change_id"]
    members = approve(mixed)
    monkeypatch.setattr("lore_library.network.service.today", lambda: date(2026, 12, 31))
    with checked(mixed, members) as batch:
        assert set(batch["sources"]) == {RAW, extra}
    if change == "expired":
        monkeypatch.setattr("lore_library.network.service.today", lambda: date(2027, 1, 1))
    else:
        library.apply({extra: data + b"More.\n" if change == "edited" else None}, "update", change)
    with pytest.raises(NetworkError, match="version-changed"), checked(mixed, members):
        pytest.fail("the other seven articles are not a release")


@pytest.mark.parametrize(
    "target, replacement",
    [(b"Jade orbits Amber.", b"Wrong quote."), (b'evidence: "k1"', b'evidence: "k9"')],
)
def test_precondition_reverifies_each_citation_and_relation(proposal, target, replacement):
    service, store, a, b, key, _ = proposal
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[-1]] = article().replace(target, replacement)
    assert changes[PATHS[-1]] != article()
    version = store.register(changes, baseline(store.library))["change_id"]
    invalid = service, store, a, b, key, version
    members = approve(invalid)
    with pytest.raises(NetworkError, match="version-changed"), checked(invalid, members):
        pytest.fail("a matching source digest alone cannot verify a citation")


def test_precondition_missing_store_stays_absent(proposal):
    service, store, _, _, key, change = proposal
    members = approve(proposal)
    missing = store.runtime_dir / "absent"
    with pytest.raises(NetworkError, match="version-changed"):
        with service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=missing):
            pytest.fail("missing candidate")
    assert not missing.exists()


def test_precondition_membership_stays_locked_through_caller_and_releases_on_error(proposal, network_db):
    members = approve(proposal)
    key = proposal[4]
    with network_db.admin_connect() as other:
        lock = "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 472))"
        with pytest.raises(RuntimeError, match="abort"), checked(proposal, members):
            assert not other.execute(lock, (key,)).fetchone()[0]
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute("SELECT 1 FROM network_library WHERE library_id=%s FOR UPDATE NOWAIT", (key,))
            raise RuntimeError("abort")
        assert other.execute(lock, (key,)).fetchone()[0]
        assert (
            other.execute(
                "SELECT 1 FROM network_library WHERE library_id=%s FOR UPDATE NOWAIT", (key,)
            ).rowcount
            == 2
        )
