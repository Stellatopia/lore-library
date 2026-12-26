"""Concurrent approval regressions: the last vote racing membership changes (issue #480).

Real PostgreSQL (a temporary database and least-privilege login per test) and real ``files``
storage in temporary directories, with synthetic text only. No model, LightRAG or production data
is used. The LightRAG stand-in is not exercised here: PMO verifies the released visibility on an
isolated LightRAG at the same candidate SHA, so this module only counts the announced incremental
update targets.

Both workers prepare on independent database connections and independent library objects and
rendezvous before either commits, so the transactions genuinely overlap; a controllable gate then
fixes which one commits first. No fixed delay decides an outcome.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_admission import network_db, revision_of
from test_pages import create_library, files_service, source_items, upload

from lore_library import files_api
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


def worker(files, database, library_id, run, gate, prepared):
    """``run(independent_service)`` after ``gate`` opens, on connections of its own."""
    libraries = files_api.OpenLibraries(files.app.state.hub)
    try:
        service = NetworkService(database.runtime_dsn, libraries)
        libraries.get(library_id)
        prepared.set()
        assert gate.wait(15), "gate never opened"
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


def approve_worker(files, database, library, queued, name, gate, prepared):
    """The vote worker of one network, prepared on its own connections."""
    return worker(
        files,
        database,
        library,
        lambda service: service.approve_with_result(name, library, queued["id"], queued["version"]),
        gate,
        prepared,
    )


def unlink_worker(files, database, library, name, gate, prepared, runtime):
    """The unlink worker of one network; committed releases reach the recording runtime."""

    def run(service):
        return service.remove_library(
            name, library, on_activated=lambda release: runtime.update_activated(release)
        )

    return worker(files, database, library, run, gate, prepared)


# -- acceptance 1: a member joins while the last vote commits ----------------------------


@pytest.mark.parametrize("joins_first", [False, True])
def test_joining_member_and_last_vote_settle_in_one_direction(files, network_db, joins_first):
    service, runtime, library, released, queued, networks, revision = world(files, network_db)
    a, b, c = networks[A], networks[B], networks[C]
    assert not service.approve_with_result(a, library, queued["id"], queued["version"])["effective"]

    join_gate, vote_gate = Gate(), Gate()
    joined, prepared_vote = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        joining = pool.submit(
            worker,
            files,
            network_db,
            library,
            lambda service, library_id=library: service.select_library(c, library_id),
            join_gate,
            joined,
        )
        voting = pool.submit(approve_worker, files, network_db, library, queued, b, vote_gate, prepared_vote)
        assert joined.wait(15) and prepared_vote.wait(15), "workers never prepared"

        if joins_first:
            join_gate.release()
            assert joining.result(timeout=30)["first"] is True
            # C joined the open round: its vote is now required, and the pages say so.
            assert [m["source_id"] for m in service.list_pending(c)] == [queued["id"]]
            page = files.get(f"/page/networks/{a}").text
            assert "已批准 1/3 · 待批知识网 beta-net、gamma-net" in page
            assert service.source_approval(library, queued["id"], queued["version"]) == UNAVAILABLE
            vote_gate.release()
            vote_b = voting.result(timeout=30)
            assert vote_b["effective"] is False and vote_b["activated_network_ids"] == []
            release = service.approve_with_result(c, library, queued["id"], queued["version"])
            assert release["effective"] is True
            assert release["activated_network_ids"] == sorted([a, b, c])
        else:
            vote_gate.release()
            release = voting.result(timeout=30)
            assert release["effective"] is True
            assert release["activated_network_ids"] == sorted([a, b])
            page = files.get(f"/page/networks/{a}").text
            assert source_items(page, "pending") == [] and "待批知识网" not in page
            join_gate.release()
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
def test_rejection_and_unlink_of_the_same_member_settle_in_one_direction(files, network_db, rejects_first):
    service, runtime, library, released, queued, networks, revision = world(files, network_db)
    a, b = networks[A], networks[B]
    assert not service.approve_with_result(a, library, queued["id"], queued["version"])["effective"]

    reject_gate, unlink_gate = Gate(), Gate()
    prepared_reject, prepared_unlink = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        refusing = pool.submit(
            worker,
            files,
            network_db,
            library,
            lambda service, library_id=library: service.reject(
                b, library_id, queued["id"], queued["version"], "并发拒绝原因"
            ),
            reject_gate,
            prepared_reject,
        )
        leaving = pool.submit(
            unlink_worker, files, network_db, library, b, unlink_gate, prepared_unlink, runtime
        )
        assert prepared_reject.wait(15) and prepared_unlink.wait(15), "workers never prepared"

        if rejects_first:
            reject_gate.release()
            saved = refusing.result(timeout=30)
            assert saved["network_id"] == b and saved["reason"] == "并发拒绝原因"
            unlink_gate.release()
            assert leaving.result(timeout=30)["removed"] is True
        else:
            unlink_gate.release()
            assert leaving.result(timeout=30)["removed"] is True
            reject_gate.release()
            outcome = refusing.result(timeout=30)
            assert isinstance(outcome, NetworkError) and outcome.reason == "library-not-selected"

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
def test_leaving_member_and_last_vote_update_each_remaining_network_once(files, network_db, leaves_first):
    service, runtime, library, released, queued, networks, revision = world(
        files, network_db, members=(A, B, C)
    )
    a, b, c = networks[A], networks[B], networks[C]
    assert not service.approve_with_result(a, library, queued["id"], queued["version"])["effective"]
    # While the round is open the queued source is usable by nobody.
    assert service.source_approval(library, queued["id"], queued["version"]) == UNAVAILABLE
    assert [m["source_id"] for m in service.list_pending(b)] == [queued["id"]]
    assert "已批准 1/3 · 待批知识网 beta-net、gamma-net" in files.get(f"/page/networks/{a}").text

    leave_gate, vote_gate = Gate(), Gate()
    prepared_leave, prepared_vote = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        leaving = pool.submit(
            unlink_worker, files, network_db, library, b, leave_gate, prepared_leave, runtime
        )
        voting = pool.submit(approve_worker, files, network_db, library, queued, c, vote_gate, prepared_vote)
        assert prepared_leave.wait(15) and prepared_vote.wait(15), "workers never prepared"

        if leaves_first:
            leave_gate.release()
            assert leaving.result(timeout=30)["removed"] is True
            assert "已批准 1/2 · 待批知识网 gamma-net" in files.get(f"/page/networks/{a}").text
            vote_gate.release()
            final = voting.result(timeout=30)
            assert final["effective"] is True
            assert final["activated_network_ids"] == sorted([a, c])
            runtime.update_activated(final)
        else:
            vote_gate.release()
            vote_c = voting.result(timeout=30)
            assert vote_c["effective"] is False and vote_c["activated_network_ids"] == []
            leave_gate.release()
            assert leaving.result(timeout=30)["removed"] is True
            # The removal claims the release of the two surviving votes in its own transaction.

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
