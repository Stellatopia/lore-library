"""Whole Wiki batches, real memberships, synthetic files. No publication or index service."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_admission import created_library, files, network_db, service_for  # noqa: F401

from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from lore_library.network.service import NetworkError
from lore_library.wiki_candidates import WikiCandidates


@pytest.fixture
def proposal(files, network_db):  # noqa: F811 - shared pytest fixtures
    network_db.migrate()
    service = service_for(files, network_db)
    key = created_library(files, "personal")["id"]
    library = service.libraries.get(key)
    library.apply({RAW: DATA}, "upload", "Synthetic evidence")
    a, b = [service.create_network(name)["id"] for name in ("alpha", "beta")]
    for network in (a, b):
        service.select_library(network, key)
        assert not service.list_pending(network)
    store = WikiCandidates(files.app.state.runtime_dir, library)
    batch = store.register(dict.fromkeys(PATHS, article()), baseline(library))
    assert len(batch["items"]) == 8
    return service, store, a, b, key, batch["change_id"]


def test_eight_articles_need_two_votes_and_only_the_last_returns_ready(proposal):
    service, store, a, b, key, change = proposal
    runtime = store.runtime_dir
    head = store.library.git.head()
    assert set(service.wiki_vote_progress(key, change, runtime_dir=runtime)["waiting"]) == {a, b}
    first = service.approve_wiki(a, key, change, runtime_dir=runtime)
    assert first["status"] == "pending" and not first["ready"] and first["waiting"] == [b]
    assert service.approve_wiki(a, key, change, runtime_dir=runtime) == first
    assert store.library.git.head() == head and not store.library.articles()
    last = service.approve_wiki(b, key, change, runtime_dir=runtime)
    assert last["status"] == "approved" and last["ready"] and not last["waiting"]
    assert set(last["approved"]) == {a, b}
    assert not service.approve_wiki(b, key, change, runtime_dir=runtime)["ready"]
    assert len(store.pending(change)["items"]) == 8
    assert store.library.git.head() == head and not store.library.articles()


@pytest.mark.parametrize("approve_first", [False, True])
def test_one_refusal_ends_the_whole_batch_and_survives_unlink_and_recompile(proposal, approve_first):
    service, store, a, b, key, change = proposal
    runtime = store.runtime_dir
    library = store.library
    head = library.git.head()
    original = store.pending(change)
    if approve_first:
        service.approve_wiki(a, key, change, runtime_dir=runtime)
    for invalid in ("   ", None, "x" * 1001):
        with pytest.raises(NetworkError, match="invalid-input"):
            service.reject_wiki(b, key, change, invalid, runtime_dir=runtime)
    rejected = service.reject_wiki(b, key, change, "  引文缺失  ", runtime_dir=runtime)
    assert rejected["status"] == "rejected" and not rejected["ready"] and not rejected["waiting"]
    assert rejected["reason"] == "引文缺失" and rejected["rejected_by"] == b
    assert service.reject_wiki(b, key, change, "改写", runtime_dir=runtime) == rejected
    with pytest.raises(NetworkError, match="wiki-rejected"):
        service.approve_wiki(a, key, change, runtime_dir=runtime)
    assert service.remove_library(b, key)["removed"]
    assert store.pending() is None
    reopened = WikiCandidates(runtime, library)
    changes = dict.fromkeys(PATHS, article())
    assert reopened.register(changes, baseline(library))["reason"] == "引文缺失"
    changes[PATHS[-1]] = article("Revised")
    new = reopened.register(changes, baseline(library))
    saved = reopened.preview(change)
    assert saved["items"] == original["items"]
    assert saved["reason"] == "引文缺失" and saved["rejected_by"] == b
    assert new["change_id"] != change and not new["reason"]
    assert service.wiki_vote_progress(key, new["change_id"], runtime_dir=runtime)["waiting"] == [a]
    assert library.git.head() == head and not library.articles()


def test_wrong_member_wrong_library_or_stale_batch_cannot_vote(proposal, files):  # noqa: F811
    service, store, a, b, key, change = proposal
    runtime = store.runtime_dir
    other = created_library(files, "other")["id"]
    service.select_library(a, other)
    outsider = service.create_network("outsider")["id"]
    with pytest.raises(NetworkError, match="library-not-selected"):
        service.approve_wiki(outsider, key, change, runtime_dir=runtime)
    with pytest.raises(NetworkError, match="version-changed"):
        service.reject_wiki(a, other, change, "wrong library", runtime_dir=runtime)
    service.approve_wiki(a, key, change, runtime_dir=runtime)
    with pytest.raises(NetworkError, match="already-approved"):
        service.reject_wiki(a, key, change, "second decision", runtime_dir=runtime)
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[0]] = article(line=2)
    new = store.register(changes, baseline(store.library))
    for stale in (None, PATHS[0], change):
        with pytest.raises(NetworkError, match="version-changed"):
            service.approve_wiki(b, key, stale, runtime_dir=runtime)
        with pytest.raises(NetworkError, match="version-changed"):
            service.reject_wiki(b, key, stale, "late", runtime_dir=runtime)
    assert store.pending() == new
    assert service.approve_wiki(b, key, new["change_id"], runtime_dir=runtime)["waiting"] == [a]


def test_a_departed_network_loses_its_vote(proposal):
    service, store, a, b, key, change = proposal
    runtime = store.runtime_dir
    service.approve_wiki(a, key, change, runtime_dir=runtime)
    assert service.remove_library(a, key)["removed"]
    with pytest.raises(NetworkError, match="library-not-selected"):
        service.reject_wiki(a, key, change, "left", runtime_dir=runtime)
    service.select_library(a, key)
    assert service.approve_wiki(b, key, change, runtime_dir=runtime)["waiting"] == [a]
    assert service.approve_wiki(a, key, change, runtime_dir=runtime)["ready"]


@pytest.mark.parametrize("duplicate", [False, True])
def test_concurrent_votes_return_ready_once(proposal, duplicate):
    service, store, a, b, key, change = proposal
    runtime = store.runtime_dir
    barrier = Barrier(2)
    if duplicate:
        service.approve_wiki(a, key, change, runtime_dir=runtime)

    def approve(network):
        barrier.wait(timeout=5)
        return service.approve_wiki(network, key, change, runtime_dir=runtime)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(approve, (b if duplicate else a, b)))
    assert sum(vote["ready"] for vote in results) == 1
    assert set(service.wiki_vote_progress(key, change, runtime_dir=runtime)["approved"]) == {a, b}
    assert not store.library.articles()


def test_concurrent_refusal_keeps_first_reason_and_ends_both_tasks(proposal):
    service, store, a, b, key, change = proposal
    barrier = Barrier(2)

    def reject(network):
        barrier.wait(timeout=5)
        return service.reject_wiki(network, key, change, f"reason {network}", runtime_dir=store.runtime_dir)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(reject, (a, b))
    assert first == second and not first["waiting"] and not first["ready"]
    saved = store.preview(change)
    assert saved["rejected_by"] in (a, b) and saved["reason"] == f"reason {saved['rejected_by']}"
    assert store.pending() is None


def test_failed_final_vote_can_be_retried_without_losing_the_first(proposal, monkeypatch):
    service, store, a, b, key, change = proposal
    runtime = store.runtime_dir
    first = service.approve_wiki(a, key, change, runtime_dir=runtime)

    def fail(*args, **kwargs):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", fail)
        with pytest.raises(OSError, match="interrupted"):
            service.approve_wiki(b, key, change, runtime_dir=runtime)
    assert service.wiki_vote_progress(key, change, runtime_dir=runtime) == first
    assert service.approve_wiki(b, key, change, runtime_dir=runtime)["ready"]
