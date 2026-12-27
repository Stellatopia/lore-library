"""Concurrent approval regressions: the last vote racing membership changes (issue #480).

Real PostgreSQL (a temporary database and least-privilege login per test) and real ``files``
storage in temporary directories, with synthetic text only. No model, LightRAG or production data
is used. The LightRAG stand-in is not exercised here: PMO verifies the released visibility on an
isolated LightRAG at the same candidate SHA, so this module only counts the announced incremental
update targets.

The two racing operations run on independent database connections and independent library
objects and their transactions genuinely overlap: the first worker pauses while it already holds
the advisory membership lock inside its open transaction (the pause wraps
``_lock_library_membership``, the same window a real contender uses, as in
``test_membership.py``); the second worker is started afterwards and the main thread waits until
``pg_locks`` shows its transaction queued on that lock before releasing the pause. No fixed
delay decides an outcome, and the two transactions are provably open at the same time.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_admission import network_db, revision_of
from test_pages import create_library, files_service, source_items, upload

from lore_library import files_api
from lore_library.network import service as network_service_module
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.service import NetworkError, NetworkService

COLLECTION = "/v1/libraries"
A, B, C = "alpha-net", "beta-net", "gamma-net"
UNAVAILABLE = {"effective": False, "network_ids": []}


@pytest.fixture
def files(tmp_path):
    """The files app with the page host the network pages accept."""
    with files_service(tmp_path / "libraries", tmp_path / "runtime") as client:
        yield client


class RecordingRuntime(NetworkRuntime):
    """The page runtime with the announced incremental updates of every release recorded."""

    def __init__(self, *args, **kwargs):
        object.__setattr__(self, "calls", [])
        super().__init__(*args, **kwargs)

    def update_activated(self, result):
        self.calls.append(list(result["activated_network_ids"]))
        super().update_activated(result)


class Gate:
    """One-way barrier the test main thread opens to fix a commit order."""

    def __init__(self):
        self._open = threading.Event()

    def release(self):
        self._open.set()

    def wait(self, timeout):
        return self._open.wait(timeout)


def gate_inside_the_membership_lock(monkeypatch):
    """Hold the first worker at the gate while its transaction already holds the membership
    lock: the pause wraps the advisory lock, so both transactions are open at once."""
    original_lock = network_service_module._lock_library_membership

    def lock_then_hold(conn, library_id):
        original_lock(conn, library_id)
        hold = getattr(threading.current_thread(), "membership_gate", None)
        if hold is not None:
            hold["ready"].set()
            assert hold["gate"].wait(15), "membership gate never opened"

    monkeypatch.setattr(network_service_module, "_lock_library_membership", lock_then_hold)


def wait_for_contender(database, timeout=10):
    """Wait until a second transaction is queued on the advisory membership lock, proving the
    two transactions overlap; ``lock_timeout`` keeps such a wait short, so this cannot drift."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with database.admin_connect() as conn:
            (waiting,) = conn.execute(
                "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
                "WHERE l.locktype = 'advisory' AND NOT l.granted AND a.datname = current_database()"
            ).fetchone()
        if waiting:
            return
        time.sleep(0.05)
    raise AssertionError("the second transaction never queued on the membership lock")


def worker(files, database, library_id, run, hold=None):
    """``run(independent_service)`` on connections of its own; ``hold`` parks this worker inside
    its open transaction while it holds the membership lock."""
    libraries = files_api.OpenLibraries(files.app.state.hub)
    try:
        service = NetworkService(database.runtime_dsn, libraries)
        libraries.get(library_id)
        if hold is not None:
            threading.current_thread().membership_gate = hold
        return run(service)
    except NetworkError as refused:
        return refused
    finally:
        libraries.close()


def world(files, database, members=(A, B)):
    """A selected library with one released source and one open approval round in every member."""
    assert database.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    service = NetworkService(database.runtime_dsn, files.app.state.libraries)
    runtime = RecordingRuntime(service, None)
    files.app.state.network = runtime
    library = create_library(files, "shared-notes")["id"]
    released = upload(files, library, "released.md", "Released observation for every member.")
    networks = {name: service.create_network(name)["id"] for name in (A, B, C)}
    for name in members:
        service.select_library(networks[name], library)
    queued = upload(files, library, "queued.md", "Queued observation awaiting every consent.")
    for name in members:
        assert [m["source_id"] for m in service.list_pending(networks[name])] == [queued["id"]]
    return service, runtime, library, released, queued, networks, revision_of(files, library)


def approve_worker(files, database, library, queued, name, hold=None):
    """The vote worker of one network, prepared on its own connections."""
    return worker(
        files,
        database,
        library,
        lambda service: service.approve_with_result(name, library, queued["id"], queued["version"]),
        hold,
    )


def unlink_worker(files, database, library, name, hold, runtime):
    """The unlink worker of one network; committed releases reach the recording runtime."""

    def run(service):
        return service.remove_library(
            name, library, on_activated=lambda release: runtime.update_activated(release)
        )

    return worker(files, database, library, run, hold)


# -- acceptance 1: a member joins while the last vote commits ----------------------------


@pytest.mark.parametrize("joins_first", [False, True])
def test_joining_member_and_last_vote_settle_in_one_direction(files, network_db, monkeypatch, joins_first):
    service, runtime, library, released, queued, networks, revision = world(files, network_db)
    a, b, c = networks[A], networks[B], networks[C]
    assert not service.approve_with_result(a, library, queued["id"], queued["version"])["effective"]

    gate_inside_the_membership_lock(monkeypatch)
    hold = {"gate": Gate(), "ready": threading.Event()}
    with ThreadPoolExecutor(max_workers=2) as pool:
        # Whichever operation goes first parks inside the membership lock; the other queues
        # behind it and only then the gate opens, fixing the commit order with both
        # transactions provably open at once.
        if joins_first:
            vote_hold = {"gate": Gate(), "ready": threading.Event()}
            joining = pool.submit(
                worker,
                files,
                network_db,
                library,
                lambda service, library_id=library: service.select_library(c, library_id),
                hold,
            )
            try:
                assert hold["ready"].wait(15), "the joining worker never took the lock"
                voting = pool.submit(approve_worker, files, network_db, library, queued, b, vote_hold)
                wait_for_contender(network_db)
                hold["gate"].release()
                selected = joining.result(timeout=30)
                assert selected["first"] is True
                # Read after C joined and while B holds the lock before recording its vote.
                assert vote_hold["ready"].wait(15), "the voting worker never took the lock"
                assert [m["source_id"] for m in service.list_pending(c)] == [queued["id"]]
                page = files.get(f"/page/networks/{a}").text
                assert "已批准 1/3" in page and "gamma-net" in page and "待批知识网" in page
                assert service.source_approval(library, queued["id"], queued["version"]) == UNAVAILABLE
            finally:
                hold["gate"].release()
                vote_hold["gate"].release()
            vote_b = voting.result(timeout=30)
            assert vote_b["effective"] is False and vote_b["activated_network_ids"] == []
            release = service.approve_with_result(c, library, queued["id"], queued["version"])
            assert release["effective"] is True
            assert release["activated_network_ids"] == sorted([a, b, c])
        else:
            voting = pool.submit(approve_worker, files, network_db, library, queued, b, hold)
            assert hold["ready"].wait(15), "the voting worker never took the lock"
            joining = pool.submit(
                worker,
                files,
                network_db,
                library,
                lambda service, library_id=library: service.select_library(c, library_id),
            )
            wait_for_contender(network_db)
            hold["gate"].release()
            release = voting.result(timeout=30)
            assert release["effective"] is True
            assert release["activated_network_ids"] == sorted([a, b])
            page = files.get(f"/page/networks/{a}").text
            assert source_items(page, "pending") == [] and "待批知识网" not in page
            selected = joining.result(timeout=30)
            assert selected["first"] is True
            # C joins whole: the released snapshot and the just released source, both approved.
            assert {m["source_id"]: m["status"] for m in selected["added"]} == {
                queued["id"]: "approved",
                released["id"]: "approved",
            }
        # The page runtime announces every committed release exactly once.
        runtime.update_activated(release)

    expected_calls = [sorted([a, b, c]) if joins_first else sorted([a, b])]
    # Either way the source is released once, with no half-effective state left behind.
    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT version, snapshot IS NOT NULL FROM network_source_activation "
            "WHERE library_id = %s AND source_id = %s",
            (library, queued["id"]),
        ).fetchall()
    assert rows == [(queued["version"], True)]
    assert runtime.calls == expected_calls
    for name in (a, b, c):
        assert service.locate(name, library, source_id=queued["id"])["status"] == "approved"
        assert service.list_pending(name) == []
    assert service.source_approval(library, queued["id"], queued["version"])["network_ids"] == sorted(
        [a, b, c]
    )
    # Repeated consent and re-reading change nothing and never announce a second release.
    again = service.approve_with_result(a, library, queued["id"], queued["version"])
    assert again["activated_network_ids"] == []
    assert service.refresh(a) == []
    assert runtime.calls == expected_calls
    page = files.get(f"/page/networks/{a}").text
    assert source_items(page, "pending") == [] and "待批知识网" not in page
    assert queued["path"] in page  # the released source is listed as approved
    assert service.source_approval(library, released["id"], released["version"])["effective"]
    assert revision_of(files, library) == revision
    assert files.get(f"{COLLECTION}/{library}/sources/{queued['id']}/content").status_code == 200


# -- acceptance 2: the rejection of a member races the unlink of that member ----------------


@pytest.mark.parametrize("rejects_first", [False, True])
def test_rejection_and_unlink_of_the_same_member_settle_in_one_direction(
    files, network_db, monkeypatch, rejects_first
):
    service, runtime, library, released, queued, networks, revision = world(files, network_db)
    a, b = networks[A], networks[B]
    assert not service.approve_with_result(a, library, queued["id"], queued["version"])["effective"]

    gate_inside_the_membership_lock(monkeypatch)
    hold = {"gate": Gate(), "ready": threading.Event()}

    def refuse(service, library_id=library):
        return service.reject(b, library_id, queued["id"], queued["version"], "并发拒绝原因")

    with ThreadPoolExecutor(max_workers=2) as pool:
        if rejects_first:
            refusing = pool.submit(worker, files, network_db, library, refuse, hold)
            assert hold["ready"].wait(15), "the refusing worker never took the lock"
            leaving = pool.submit(unlink_worker, files, network_db, library, b, None, runtime)
            wait_for_contender(network_db)
            hold["gate"].release()
            saved = refusing.result(timeout=30)
            assert saved["network_id"] == b and saved["reason"] == "并发拒绝原因"
            assert leaving.result(timeout=30)["removed"] is True
        else:
            leaving = pool.submit(unlink_worker, files, network_db, library, b, hold, runtime)
            assert hold["ready"].wait(15), "the leaving worker never took the lock"
            refusing = pool.submit(worker, files, network_db, library, refuse)
            wait_for_contender(network_db)
            hold["gate"].release()
            assert leaving.result(timeout=30)["removed"] is True
            # The refusal passed its membership check before the unlink committed, so the
            # mapping is gone once it reaches the post-lock check: the rejection cannot land
            # (a page or client retry sees the removed association, not a saved reason).
            outcome = refusing.result(timeout=30)
            assert isinstance(outcome, NetworkError) and outcome.reason == "mapping-not-found"

    if rejects_first:
        # The rejection keeps its reason and its rejecting network without the association.
        assert service.source_rejection(library, queued["id"]) == saved
        assert runtime.calls == []
        assert service.source_approval(library, queued["id"], queued["version"]) == UNAVAILABLE
        assert [m["source_id"] for m in service.list_pending(a)] == []
    else:
        # B lost its vote before refusing: the remaining network alone judges the source.
        assert service.source_rejection(library, queued["id"]) is None
        assert runtime.calls == [sorted([a])]
        assert service.source_approval(library, queued["id"], queued["version"]) == {
            "effective": True,
            "network_ids": [a],
        }
        # Refreshing the membership and retrying the refused rejection changes nothing.
        assert service.list_libraries(b) == []
        with pytest.raises(NetworkError, match="library-not-selected"):
            service.reject(b, library, queued["id"], queued["version"], "并发拒绝原因")
        assert service.source_rejection(library, queued["id"]) is None

    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT source_id, snapshot IS NOT NULL FROM network_source_activation WHERE library_id = %s",
            (library,),
        ).fetchall()
    assert rows == [(queued["id"], not rejects_first)]
    assert [entry["library_id"] for entry in service.list_libraries(b)] == []
    assert service.list_mappings(b, library_id=library) == []
    mapping = service.locate(a, library, source_id=queued["id"])
    assert mapping["status"] == ("rejected" if rejects_first else "approved")
    assert [entry["library_id"] for entry in service.list_libraries(a)] == [library]
    assert service.source_approval(library, released["id"], released["version"])["effective"]
    assert revision_of(files, library) == revision


# -- acceptance 3: a member leaves while the last vote commits ------------------------------


@pytest.mark.parametrize("leaves_first", [False, True])
def test_leaving_member_and_last_vote_update_each_remaining_network_once(
    files, network_db, monkeypatch, leaves_first
):
    service, runtime, library, released, queued, networks, revision = world(
        files, network_db, members=(A, B, C)
    )
    a, b, c = networks[A], networks[B], networks[C]
    assert not service.approve_with_result(a, library, queued["id"], queued["version"])["effective"]
    # While the round is open the queued source is usable by nobody.
    assert service.source_approval(library, queued["id"], queued["version"]) == UNAVAILABLE
    assert [m["source_id"] for m in service.list_pending(b)] == [queued["id"]]
    assert "已批准 1/3 · 待批知识网 beta-net、gamma-net" in files.get(f"/page/networks/{a}").text

    gate_inside_the_membership_lock(monkeypatch)
    hold = {"gate": Gate(), "ready": threading.Event()}
    with ThreadPoolExecutor(max_workers=2) as pool:
        if leaves_first:
            vote_hold = {"gate": Gate(), "ready": threading.Event()}
            leaving = pool.submit(unlink_worker, files, network_db, library, b, hold, runtime)
            try:
                assert hold["ready"].wait(15), "the leaving worker never took the lock"
                voting = pool.submit(approve_worker, files, network_db, library, queued, c, vote_hold)
                wait_for_contender(network_db)
                hold["gate"].release()
                assert leaving.result(timeout=30)["removed"] is True
                # Read after B left and while C holds the lock before recording its vote.
                assert vote_hold["ready"].wait(15), "the voting worker never took the lock"
                page = files.get(f"/page/networks/{a}").text
                assert "beta-net" not in page and "gamma-net" in page
            finally:
                hold["gate"].release()
                vote_hold["gate"].release()
            final = voting.result(timeout=30)
            assert final["effective"] is True
            assert final["activated_network_ids"] == sorted([a, c])
            runtime.update_activated(final)
        else:
            voting = pool.submit(approve_worker, files, network_db, library, queued, c, hold)
            assert hold["ready"].wait(15), "the voting worker never took the lock"
            leaving = pool.submit(unlink_worker, files, network_db, library, b, None, runtime)
            wait_for_contender(network_db)
            hold["gate"].release()
            vote_c = voting.result(timeout=30)
            assert vote_c["effective"] is False and vote_c["activated_network_ids"] == []
            # The removal claims the release of the two surviving votes in its own transaction.
            assert leaving.result(timeout=30)["removed"] is True

    # A and C were announced for exactly one incremental update; B is gone and never announced.
    assert runtime.calls == [sorted([a, c])]
    for name in (a, c):
        assert service.locate(name, library, source_id=queued["id"])["status"] == "approved"
        assert service.list_pending(name) == []
        assert [entry["library_id"] for entry in service.list_libraries(name)] == [library]
    assert service.list_libraries(b) == []
    assert service.list_mappings(b) == []
    assert service.source_approval(library, queued["id"], queued["version"]) == {
        "effective": True,
        "network_ids": sorted([a, c]),
    }
    # The other sources stay queryable, and the personal library never changed.
    assert service.source_approval(library, released["id"], released["version"]) == {
        "effective": True,
        "network_ids": sorted([a, c]),
    }
    assert service.locate(a, library, source_id=released["id"])["status"] == "approved"
    assert revision_of(files, library) == revision
    assert files.get(f"{COLLECTION}/{library}/sources/{queued['id']}/content").content.startswith(
        b"Queued observation"
    )
    with network_db.admin_connect() as conn:
        rows = conn.execute(
            "SELECT source_id, snapshot IS NOT NULL FROM network_source_activation WHERE library_id = %s",
            (library,),
        ).fetchall()
    assert rows == [(queued["id"], True)]
    # The management page counts the two remaining members and shows no open round.
    page = files.get(f"/page/networks/{a}").text
    assert source_items(page, "pending") == [] and "待批知识网" not in page
    assert service.list_pending(b) == []
    # A repeated consent announces nothing further.
    again = service.approve_with_result(c, library, queued["id"], queued["version"])
    assert again["activated_network_ids"] == []
    assert runtime.calls == [sorted([a, c])]
