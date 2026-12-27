"""The ``POST /v1/networks/{network_id}/approve`` write endpoint over real votes, a temporary
PostgreSQL database and file originals: one request casts one network's vote on one original
at one named version, and the incremental update of every member network still runs exactly
once, whether the vote arrives through the pages or through this endpoint.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_admission import (
    OCTET,
    SAMPLE_DATE,
    attach_network,
    created_library,
    shared_submission,
)
from test_admission import SOURCES as SOURCES
from test_admission import (
    files as files,
)
from test_admission import (
    network_db as network_db,
)

from lore_library import clock
from lore_library.network.service import NetworkError

APPROVE = "/v1/networks/{network_id}/approve"


def submitted_until(files, network_db, until):
    """Two networks over one library whose only original carries a ``valid_until``."""
    network_db.migrate()
    service = attach_network(files, network_db)
    library = created_library(files, "validity-lab")["id"]
    networks = [service.create_network(f"validity-{n}")["id"] for n in range(2)]
    for network in networks:
        service.select_library(network, library)
    uploaded = files.post(
        SOURCES.format(library_id=library),
        params={"filename": "dated.md", "valid_until": until},
        content=b"# Dated\n\nA synthetic observation.\n",
        headers=OCTET,
    )
    assert uploaded.status_code == 201, uploaded.text
    original = uploaded.json()
    return service, networks, (library, original["id"], original["version"])


def approve(client, network, library_id, source_id, version):
    return client.post(
        APPROVE.format(network_id=network),
        json={"library_id": library_id, "source_id": source_id, "version": version},
    )


def trigger_counts(client):
    """Replace the runtime's incremental-update entry with a counting stub."""
    calls = []
    runtime = client.app.state.network
    object.__setattr__(
        runtime,
        "update_activated",
        lambda result: calls.append(list(result["activated_network_ids"])),
    )
    return calls


def test_api_approval_follows_the_page_order_and_updates_once(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    calls = trigger_counts(files)

    first = approve(files, a, lib, source_id, version)
    assert first.status_code == 200, first.text
    first = first.json()
    assert (first["library_id"], first["source_id"], first["version"], first["status"]) == (
        lib,
        source_id,
        version,
        "approved",
    )
    assert first["decision"] == "pending" and first["rejection"] is None
    assert {n["network_id"]: n["status"] for n in first["networks"]} == {a: "approved", b: "pending"}
    assert first["pending_network_ids"] == [b]
    assert calls == []

    last = approve(files, b, lib, source_id, version)
    assert last.status_code == 200, last.text
    last = last.json()
    assert last["decision"] == "approved" and last["pending_network_ids"] == []
    assert all(n["status"] == "approved" for n in last["networks"])
    # One incremental update for every member network, in the response background.
    assert calls == [sorted([a, b])]

    repeat = approve(files, b, lib, source_id, version)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["decision"] == "approved"
    assert calls == [sorted([a, b])]  # a repeated vote resends nothing
    assert service.source_approval(lib, source_id, version)["network_ids"] == sorted([a, b])


def test_approval_stays_per_request_and_new_associations_follow_the_current_scope(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    assert approve(files, a, lib, source_id, version).status_code == 200
    # A's approval is only A's: B still waits, and its own request is what records B's vote.
    pending = files.get(f"/v1/networks/{b}/pending").json()["items"]
    assert pending == [
        {"library_id": lib, "source_id": source_id, "version": version, "filename": "sample.md"}
    ]
    assert service.approve_with_result(b, *source)["activated_network_ids"] == sorted([a, b])

    # After the approval is effective, a newly associated network joins an approved source.
    c = service.create_network("third")["id"]
    service.select_library(c, lib)
    later = approve(files, c, lib, source_id, version)
    assert later.status_code == 200 and later.json()["status"] == "approved"
    assert later.json()["decision"] == "approved"
    assert files.get(f"/v1/networks/{c}/pending").json()["items"] == []


def recorded_votes(database):
    """The explicit votes the database holds across every network."""
    with database.admin_connect() as conn:
        return conn.execute("SELECT count(*) FROM network_source WHERE explicit_vote").fetchone()[0]


def test_approval_refuses_unknown_or_wrong_versions_and_missing_fields(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    missing = files.post(APPROVE.format(network_id=a), json={"library_id": lib, "source_id": source_id})
    assert missing.status_code == 422 and missing.json()["type"].endswith(":invalid-input")
    bad_version = files.post(
        APPROVE.format(network_id=a),
        json={"library_id": lib, "source_id": source_id, "version": "2"},
    )
    assert bad_version.status_code == 422 and bad_version.json()["type"].endswith(":invalid-input")
    unknown_network = approve(files, str(uuid4()), lib, source_id, version)
    assert unknown_network.status_code == 404
    assert unknown_network.json()["type"].endswith(":network-not-found")
    unknown_library = approve(files, a, str(uuid4()), source_id, version)
    assert unknown_library.status_code == 404
    wrong_version = approve(files, a, lib, source_id, version + 1)
    assert wrong_version.status_code == 409
    assert wrong_version.json()["type"].endswith(":invalid-source-state")
    assert recorded_votes(network_db) == 0
    assert service.list_pending(a)[0]["source_id"] == source_id


def test_approval_refuses_departed_networks_and_rejected_sources(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    assert service.remove_library(a, lib)["removed"]
    departed = approve(files, a, lib, source_id, version)
    assert departed.status_code == 404
    assert departed.json()["type"].endswith(":source-not-found")
    service.select_library(a, lib)
    service.reject(a, lib, source_id, version, "wrong calibration")
    rejected = approve(files, b, lib, source_id, version)
    assert rejected.status_code == 409
    assert rejected.json()["type"].endswith(":invalid-source-state")
    assert recorded_votes(network_db) == 0


@pytest.mark.parametrize("same_last", [False, True])
def test_concurrent_last_votes_trigger_the_update_exactly_once(files, network_db, same_last):
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    if same_last:
        assert approve(files, a, lib, source_id, version).status_code == 200
    calls = trigger_counts(files)
    barrier = threading.Barrier(2, timeout=10)

    def vote(network):
        barrier.wait()
        return approve(files, network, lib, source_id, version)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(vote, network) for network in ((b, b) if same_last else (a, b))]
        responses = [future.result(timeout=15) for future in futures]
    decisions = []
    for response in responses:
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "approved"
        decisions.append(response.json()["decision"])
    # Each request reports the progress of its own transaction: the vote that completes the
    # snapshot answers approved, the racing one may still have read its own vote as pending.
    assert "approved" in decisions
    assert calls == [sorted([a, b])]
    assert service.source_approval(lib, source_id, version)["network_ids"] == sorted([a, b])
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM network_index_build").fetchone() == (0,)


def test_a_failed_progress_report_rolls_the_vote_back_and_the_retry_delivers_once(
    files, network_db, monkeypatch
):
    """The progress report is read inside the vote's transaction: if it fails, the vote is
    not committed, so the retry records it once, and neither attempt resends the update."""
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    calls = trigger_counts(files)
    monkeypatch.setattr(
        service,
        "_admission_progress",
        lambda *args: (_ for _ in ()).throw(NetworkError("admission-read-failed")),
    )
    failed = approve(files, a, lib, source_id, version)
    assert failed.status_code == 503
    assert failed.json()["type"].endswith(":persistence-unavailable")
    assert recorded_votes(network_db) == 0
    assert calls == []
    monkeypatch.undo()
    assert approve(files, a, lib, source_id, version).status_code == 200
    assert approve(files, b, lib, source_id, version).json()["decision"] == "approved"
    assert calls == [sorted([a, b])]
    assert service.source_approval(lib, source_id, version)["network_ids"] == sorted([a, b])


def test_an_original_past_its_own_valid_until_is_no_longer_approved(files, network_db, monkeypatch):
    """The last valid day still accepts votes; from the next day on the shared pending list
    hides the original and neither page nor API can approve it into the networks."""
    service, (a, b), source = submitted_until(files, network_db, SAMPLE_DATE.isoformat())
    lib, source_id, version = source
    monkeypatch.setattr(clock, "today", lambda: SAMPLE_DATE)
    last_day = approve(files, a, lib, source_id, version)
    assert last_day.status_code == 200, last_day.text
    assert last_day.json()["status"] == "approved"

    monkeypatch.setattr(clock, "today", lambda: SAMPLE_DATE.replace(day=SAMPLE_DATE.day + 1))
    assert files.get(f"/v1/networks/{b}/pending").json()["items"] == []
    late = approve(files, b, lib, source_id, version)
    assert late.status_code == 409
    assert late.json()["type"].endswith(":invalid-source-state")
    assert service.source_approval(lib, source_id, version) == {
        "effective": False,
        "network_ids": [],
    }
    with network_db.admin_connect() as conn:
        votes = conn.execute("SELECT count(*) FROM network_source WHERE explicit_vote").fetchone()[0]
    assert votes == 1  # only the vote of the last valid day stands
