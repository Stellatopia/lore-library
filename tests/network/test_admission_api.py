"""Read-only approval API over real votes, a temporary PostgreSQL database and file originals."""

from uuid import uuid4

from test_admission import created_library, rewritten_source, shared_submission, uploaded
from test_admission import files as files
from test_admission import network_db as network_db


def admission_path(source):
    library, source_id, _version = source
    return f"/v1/libraries/{library}/sources/{source_id}/admission"


def admission(client, source):
    response = client.get(admission_path(source))
    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["library_id"], result["source_id"], result["version"]) == source
    return result


def pending(client, network):
    response = client.get(f"/v1/networks/{network}/pending")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_read_pending_and_progress_until_the_last_approval(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    lib, source_id, version = source
    expected = [{"library_id": lib, "source_id": source_id, "version": version, "filename": "sample.md"}]
    assert pending(files, a) == pending(files, b) == expected
    before = admission(files, source)
    assert before["decision"] == "pending" and before["rejection"] is None
    assert before["pending_network_ids"] == sorted([a, b])
    assert all(n["status"] == "pending" for n in before["networks"])
    service.approve(a, *source)
    assert pending(files, a) == [] and pending(files, b) == expected
    first = admission(files, source)
    assert first["decision"] == "pending" and first["pending_network_ids"] == [b]
    assert {n["network_id"]: n["status"] for n in first["networks"]} == {a: "approved", b: "pending"}
    assert admission(files, source) == first
    assert service.approve_with_result(b, *source)["activated_network_ids"] == sorted([a, b])
    approved = admission(files, source)
    assert approved["decision"] == "approved" and approved["pending_network_ids"] == []
    assert all(n["status"] == "approved" for n in approved["networks"])
    assert pending(files, b) == []
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM network_index_build").fetchone() == (0,)


def test_rejection_survives_unlink_and_is_scoped_to_its_library(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    other = created_library(files, "ordinary")["id"]
    twin = uploaded(files, other, "sample.md", b"# Sample\n\nA synthetic observation.\n")
    assert twin["id"] == source[1]
    ordinary = (other, twin["id"], twin["version"])
    service.reject(a, *source, "incorrect calibration")
    rejected = admission(files, source)
    assert rejected["decision"] == "rejected" and rejected["pending_network_ids"] == []
    assert rejected["rejection"] == {"network_id": a, "version": source[2], "reason": "incorrect calibration"}
    assert {n["network_id"]: n["status"] for n in rejected["networks"]} == {a: "rejected", b: "closed"}
    for net in (a, b):
        assert pending(files, net) == []
        assert service.remove_library(net, source[0])["removed"]
    after = admission(files, source)
    assert after == {**rejected, "networks": []}
    plain = admission(files, ordinary)
    assert plain["decision"] == "not_required" and plain["rejection"] is None and plain["networks"] == []
    assert files.get(admission_path(source).removesuffix("/admission")).json()["status"] == "current"


def test_membership_changes_recalculate_waiting_networks(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    c = service.create_network("third")["id"]
    service.approve(a, *source)
    service.select_library(c, source[0])
    assert admission(files, source)["pending_network_ids"] == sorted([b, c])
    assert service.remove_library(b, source[0])["removed"]
    assert admission(files, source)["pending_network_ids"] == [c]
    assert service.remove_library(c, source[0])["removed"]
    assert admission(files, source)["decision"] == "approved"
    later = uploaded(files, source[0], "later.md", b"Another specimen.")
    later_key = (source[0], later["id"], later["version"])
    assert admission(files, later_key)["pending_network_ids"] == [a]
    assert service.remove_library(a, source[0])["removed"]
    assert admission(files, later_key)["decision"] == "not_required"
    service.select_library(c, source[0])
    assert admission(files, later_key)["decision"] == "approved" and pending(files, c) == []


def test_reads_fail_closed_on_changed_expired_or_missing_originals(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    service.approve(a, *source)
    disk = files.app.state.libraries.get(source[0])
    path = service.locate(a, source[0], source_id=source[1])["path"]
    disk.apply({path: rewritten_source(disk, path, "Changed material.\n")}, "edit", "drift")
    assert pending(files, b) == []
    current = files.get(admission_path(source)).json()
    assert current["decision"] == "pending"
    assert current["pending_network_ids"] == sorted([a, b])
    base = admission_path(source).removesuffix("/admission")
    assert files.post(base + "/expire", json={}).status_code == 200
    expired = files.get(admission_path(source))
    assert expired.status_code == 409 and expired.json()["type"].endswith(":invalid-source-state")
    assert pending(files, b) == []
    for key, kind in (
        ((str(uuid4()), source[1], 1), "library-not-found"),
        ((source[0], "f" * 64, 1), "source-not-found"),
    ):
        response = files.get(admission_path(key))
        assert response.status_code == 404 and response.json()["type"].endswith(":" + kind)
    assert files.get(f"/v1/networks/{uuid4()}/pending").status_code == 404
    assert files.get("/v1/networks/not-a-uuid/pending").status_code == 422


def test_prior_votes_and_release_do_not_approve_a_different_snapshot(files, network_db):
    service, (a, b), source = shared_submission(files, network_db)
    service.approve(a, *source)
    with network_db.admin_connect() as conn:
        conn.execute(
            "UPDATE network_source SET version = %s WHERE library_id = %s AND source_id = %s",
            (source[2] - 1, *source[:2]),
        )
    current = admission(files, source)
    assert current["decision"] == "pending" and current["pending_network_ids"] == sorted([a, b])
    assert pending(files, b) == []
    service.approve(b, *source)
    assert admission(files, source)["pending_network_ids"] == [a]
    service.approve(a, *source)
    assert admission(files, source)["decision"] == "approved"
    disk = files.app.state.libraries.get(source[0])
    path = service.locate(a, source[0], source_id=source[1])["path"]
    disk.apply({path: rewritten_source(disk, path, "Changed after release.\n")}, "edit", "drift")
    changed = admission(files, source)
    assert changed["decision"] == "pending" and changed["pending_network_ids"] == sorted([a, b])
    assert all(n["status"] == "pending" for n in changed["networks"])
    base = admission_path(source).removesuffix("/admission")
    assert files.post(base + "/remove", json={}).status_code == 200
    removed = files.get(admission_path(source))
    assert removed.status_code == 404 and removed.json()["type"].endswith(":source-not-found")
