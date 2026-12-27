"""The ``POST /v1/networks/{network_id}/approve`` write endpoint over real votes, a temporary
PostgreSQL database and file originals: one request casts one network's vote on one original
at one named version, and the incremental update of every member network still runs exactly
once, whether the vote arrives through the pages or through this endpoint.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_admission import files as files
from test_admission import network_db as network_db
from test_admission import shared_submission

APPROVE = "/v1/networks/{network_id}/approve"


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
    for response in responses:
        assert response.status_code == 200, response.text
        assert response.json()["decision"] == "approved"
        assert response.json()["status"] == "approved"
    assert calls == [sorted([a, b])]
    assert service.source_approval(lib, source_id, version)["network_ids"] == sorted([a, b])
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM network_index_build").fetchone() == (0,)
