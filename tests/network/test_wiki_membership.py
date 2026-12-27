"""Wiki whole-batch approvals recomputed through membership changes (issue #540).

Real isolated PostgreSQL and a local LightRAG stand-in, as in ``test_rebuild``. A membership
change — a network joining or leaving — rejudges the still-pending whole-batch candidate against
the members right now: a join only opens the round wider, and a leave that completes the
unanimity commits the batch in the removal transaction itself, exactly once. At the last unlink
the valid pending batch is released ordinarily to the personal library. Rejected or stale
candidates never revive, and a departed network is neither a voter nor a sync target.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from test_admission import created_library
from test_admission import files as files
from test_admission import network_db as network_db
from test_rebuild import TEST_KEY
from test_rebuild import fake_lightrag as fake_lightrag  # noqa: F401

import lore_library.network.service as service_module
from files.test_wiki_candidates import DATA, PATHS, RAW, article, baseline
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError
from lore_library.wiki_candidates import WikiCandidates


@pytest.fixture
def world(files, network_db, fake_lightrag):
    network_db.migrate()
    remote = LightRAGClient(fake_lightrag.url, api_key=TEST_KEY, poll_interval=0.01, timeout=10)
    index = NetworkIndexService(
        network_db.runtime_dsn, files.app.state.libraries, remote, files.app.state.runtime_dir
    )
    service = index.network
    files.app.state.network = NetworkRuntime(service, index)
    key = created_library(files, "personal")["id"]
    library = service.libraries.get(key)
    library.apply({RAW: DATA}, "upload", "Synthetic evidence")
    store = WikiCandidates(files.app.state.runtime_dir, library)
    yield files, service, store, fake_lightrag, key, library
    files.app.state.network = None


def network(world, name):
    files, service, _store, _fake, key, _library = world
    network_id = service.create_network(name)["id"]
    service.select_library(network_id, key)
    assert not service.list_pending(network_id)
    # The network indexes the pre-release state, so a later sync has a ready build to update.
    assert files.app.state.network.index.rebuild(network_id)["status"] == "succeeded"
    return network_id


def register_batch(world, changes=None):
    _files, _service, store, _fake, _key, _library = world
    return store.register(changes or dict.fromkeys(PATHS[:3], article()), baseline(store.library))[
        "change_id"
    ]


def test_a_join_opens_the_round_and_a_leave_keeps_waiting_on_the_joiner(world):
    files, service, store, fake, key, library = world
    a, b = network(world, "alpha"), network(world, "beta")
    change = register_batch(world)
    head = library.git.head()
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    c = network(world, "gamma")
    progress = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)
    assert sorted(progress["waiting"]) == sorted([b, c])
    assert service.remove_library(b, key)["removed"]
    assert service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["waiting"] == [c]
    assert library.git.head() == head and not library.articles()  # still waiting, nothing released
    assert service.approve_wiki(c, key, change, runtime_dir=store.runtime_dir)["ready"]
    published = service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert sorted(published["approved"]) == sorted([a, c])
    assert set(published["sync"]) == {a, c}  # the departed network is not a sync target
    again = service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert again["sync"] is None and again["commit"] == published["commit"]


def test_a_leave_that_completes_the_round_publishes_the_batch_once(world):
    files, service, store, fake, key, library = world
    a, b = network(world, "alpha"), network(world, "beta")
    change = register_batch(world)
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    head = library.git.head()
    submitted = len(fake.inserted)
    service.remove_library(b, key)
    # The removal itself claimed the release: one commit, the record saved beside it.
    assert sorted(row["path"] for row in library.articles()) == sorted(PATHS[:3])
    assert library.history()[1]["commit"] == head
    assert store.preview(change)["published"]["commit"] == library.git.head()
    assert len(fake.inserted) - submitted == 4  # alpha alone was synced: three articles, relations
    again = service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert again["sync"] is None and again["commit"] == library.git.head()


def test_the_last_leave_releases_the_valid_pending_batch_ordinarily(world):
    files, service, store, fake, key, library = world
    a, b = network(world, "alpha"), network(world, "beta")
    change = register_batch(world)
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    submitted = len(fake.inserted)
    # Alpha itself departs first: the round stays open on beta's missing vote.
    assert service.remove_library(a, key)["removed"]
    assert not library.articles()
    assert store.preview(change).get("published") is None
    assert service.remove_library(b, key)["removed"]
    # The empty electorate released the pending batch ordinarily, with no network to sync.
    assert sorted(row["path"] for row in library.articles()) == sorted(PATHS[:3])
    assert store.preview(change)["published"]["commit"] == library.git.head()
    assert len(fake.inserted) == submitted


def test_a_rejected_batch_is_never_revived_by_membership_changes(world):
    files, service, store, fake, key, library = world
    a, b, c = (network(world, name) for name in ("alpha", "beta", "gamma"))
    change = register_batch(world)
    service.reject_wiki(b, key, change, "引文缺失", runtime_dir=store.runtime_dir)
    for network_id in (b, a, c):
        assert service.remove_library(network_id, key)["removed"]
    saved = store.preview(change)
    assert saved["reason"] == "引文缺失" and saved.get("published") is None
    assert not library.articles()


def test_an_expired_original_keeps_the_pending_batch_unreleased(world, monkeypatch):
    from datetime import date
    from hashlib import sha256

    from lore_library.library_disk import raw_file

    files, service, store, fake, key, library = world
    a, b = network(world, "alpha"), network(world, "beta")
    path, evidence = raw_file(
        "dated.md", b"Dated evidence.\n", ingested="2026-01-02", lore={"lore_valid_until": "2026-12-31"}
    )
    library.apply({path: evidence}, "upload", "expiring evidence")
    changes = {PATHS[0]: article().replace(RAW.encode(), path.encode())}
    base = {**baseline(library), path: sha256(evidence).hexdigest()}
    change = store.register(changes, base)["change_id"]
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    monkeypatch.setattr("lore_library.network.service.today", lambda: date(2027, 1, 1))
    assert service.remove_library(b, key)["removed"]  # the original expired: nothing releases
    assert not library.articles() and store.preview(change).get("published") is None


def test_a_failed_removal_commit_keeps_the_round_waiting_and_the_retry_publishes_once(world, network_db):
    """A removal whose final commit fails must not leave a claimed release behind (issue #540
    rework): the round still waits on the remaining vote, and the retry publishes exactly once."""
    files, service, store, fake, key, library = world
    a, b = network(world, "alpha"), network(world, "beta")
    change = register_batch(world)
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    head = library.git.head()
    submitted = len(fake.inserted)
    with network_db.admin_connect() as admin:
        admin.execute(
            "CREATE FUNCTION fail_removal() RETURNS trigger LANGUAGE plpgsql AS"
            " $$ BEGIN RAISE EXCEPTION 'removal commit failed'; END $$"
        )
        admin.execute(
            "CREATE CONSTRAINT TRIGGER fail_removal_commit AFTER DELETE ON network_library"
            " DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_removal()"
        )
    with pytest.raises(psycopg.errors.RaiseException):
        service.remove_library(b, key)
    with network_db.admin_connect() as admin:
        admin.execute("DROP TRIGGER fail_removal_commit ON network_library")
        admin.execute("DROP FUNCTION fail_removal()")
    # The rollback stands: two members, still waiting on beta, nothing published or synced.
    progress = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)
    assert set(progress["selected_at"]) == {a, b} and progress["waiting"] == [b]
    assert not library.articles()
    assert store.preview(change).get("published") is None
    assert len(fake.inserted) == submitted
    # The retry commits the removal and claims the release, exactly once.
    assert service.remove_library(b, key)["removed"]
    assert sorted(row["path"] for row in library.articles()) == sorted(PATHS[:3])
    assert store.preview(change)["published"]["commit"] == library.git.head()
    assert library.history()[1]["commit"] == head  # one commit for the whole batch
    assert len(fake.inserted) - submitted == 4  # alpha alone was synced
    again = service.publish_wiki(key, change, runtime_dir=store.runtime_dir)
    assert again["sync"] is None and again["commit"] == library.git.head()


def test_the_last_claim_and_a_stale_vote_overlap_without_starving(world, monkeypatch):
    """The claim holds the locks in the vote order — library first, membership second — so an
    old selected_at vote queued behind it is refused on business grounds instead of both
    threads waiting on each other's lock (issue #540 rework)."""
    files, service, store, fake, key, library = world
    a, b = network(world, "alpha"), network(world, "beta")
    change = register_batch(world)
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    members_now = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["selected_at"]
    stale = dict(members_now, **{b: members_now[a]})  # a vote judged at a selection that is gone
    real = service_module._wiki_approvals
    fired, outcomes = [], []

    def overlapping_vote():
        try:
            service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir, selected_at=stale)
            outcomes.append(None)
        except NetworkError as error:
            outcomes.append(error)

    def hooked(batch, members):
        result = real(batch, members)
        if not fired:
            fired.append(1)
            threading.Thread(target=overlapping_vote).start()
            time.sleep(0.5)  # the vote queues behind the locks this claim holds
            assert not outcomes  # queued, not yet refused
        return result

    monkeypatch.setattr(service_module, "_wiki_approvals", hooked)
    with ThreadPoolExecutor(1) as pool:
        removal = pool.submit(service.remove_library, b, key)
        assert removal.result(timeout=30)["removed"]
    assert fired, "the overlapping vote never ran against the claim"
    for _ in range(100):
        if outcomes:
            break
        time.sleep(0.1)
    assert outcomes and isinstance(outcomes[0], NetworkError)  # refused on business grounds
    assert store.preview(change)["published"]["commit"] == library.git.head()
    assert not [row for row in library.articles() if row["path"] not in PATHS[:3]]
