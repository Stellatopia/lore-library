"""The ``POST /v1/networks/{network_id}/reject`` write endpoint over real rejections, a
temporary PostgreSQL database and file originals: one request rejects one original for one
network at one named version with the required reason, through the same single-network
rejection service as the knowledge network pages, and neither a repeat nor a late call
overwrites the first saved reason.
"""

from uuid import uuid4

import pytest
from test_admission import (
    OCTET,
    attach_network,
    shared_submission,
)
from test_admission import SOURCES as SOURCES
from test_admission import (
    files as files,
)
from test_admission import (
    network_db as network_db,
)

REJECT = "/v1/networks/{network_id}/reject"


def reject(client, network, library_id, source_id, version, reason):
    return client.post(
        REJECT.format(network_id=network),
        json={"library_id": library_id, "source_id": source_id, "version": version, "reason": reason},
    )


def submitted(files, network_db):
    return shared_submission(files, network_db)


def test_api_rejection_ends_the_whole_approval_like_the_page(files, network_db):
    service, networks, source = submitted(files, network_db)
    a, b = networks
    lib, source_id, version = source
    # One consent first: the rejection must end it for every network.
    assert service.approve_with_result(a, lib, source_id, version)["mapping"]["status"] == "approved"

    response = reject(files, b, lib, source_id, version, "内容与该网无关")
    assert response.status_code == 200, response.text
    rejection = response.json()
    assert rejection == {
        "library_id": lib,
        "source_id": source_id,
        "version": version,
        "network_id": b,
        "reason": "内容与该网无关",
        "decided_at": rejection["decided_at"],
    }
    # No operative todo is left, no incremental update exists and the original stays unreadable.
    assert service.source_approval(lib, source_id, version) == {"effective": False, "network_ids": []}
    assert service.list_pending(a) == []
    assert service.list_pending(b) == []
    assert [mapping["status"] for mapping in service.list_mappings(a)] == ["rejected"]
    assert [mapping["status"] for mapping in service.list_mappings(b)] == ["rejected"]
    assert service.source_rejection(lib, source_id) == rejection
    admission = service.source_admission(lib, source_id)
    assert admission["decision"] == "rejected"
    assert admission["rejection"]["reason"] == "内容与该网无关"
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT count(*) FROM public.network_source_activation WHERE snapshot IS NOT NULL"
        ).fetchone() == (0,)


def test_api_rejection_repeats_and_late_calls_keep_the_first_reason(files, network_db):
    service, (a, b), source = submitted(files, network_db)
    lib, source_id, version = source
    first = reject(files, a, lib, source_id, version, "来源不可信")
    assert first.status_code == 200, first.text

    again = reject(files, a, lib, source_id, version, "另写的原因")
    late = reject(files, b, lib, source_id, version, "迟到的意见")
    assert again.status_code == late.status_code == 200, (again.text, late.text)
    assert again.json() == late.json() == first.json()
    assert service.source_rejection(lib, source_id)["reason"] == "来源不可信"
    with pytest.raises(Exception) as blocked:
        service.approve_with_result(b, lib, source_id, version)
    assert getattr(blocked.value, "reason", "") == "source-rejected"


def test_api_rejection_refuses_blank_reasons_and_wrong_versions(files, network_db):
    service, (a, b), source = submitted(files, network_db)
    lib, source_id, version = source

    for body in (
        {"library_id": lib, "source_id": source_id, "version": version, "reason": "   "},
        {"library_id": lib, "source_id": source_id, "version": version},
        {"library_id": lib, "source_id": source_id, "version": version, "reason": "原因", "extra": 1},
        {"library_id": lib, "source_id": source_id, "version": "2", "reason": "原因"},
    ):
        response = files.post(REJECT.format(network_id=a), json=body)
        assert response.status_code == 422, (body, response.text)
        assert response.json()["type"].endswith("invalid-input")

    mismatch = reject(files, a, lib, source_id, version + 1, "原因")
    assert mismatch.status_code == 409, mismatch.text
    assert mismatch.json()["type"].endswith("invalid-source-state")
    absent = reject(files, a, lib, "0" * 64, version, "原因")
    assert absent.status_code == 404, absent.text
    assert absent.json()["type"].endswith("source-not-found")
    unknown = reject(files, str(uuid4()), lib, source_id, version, "原因")
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["type"].endswith("network-not-found")
    # Nothing was refused by the refused calls: both todos remain.
    assert service.list_pending(a) and service.list_pending(b)
    assert service.source_rejection(lib, source_id) is None


def test_api_rejection_refuses_a_completed_approval(files, network_db):
    """After every network has voted, a late rejection must not strip the approval: the page
    and the API share the service's refusal, and the recorded decision stays untouched."""
    service, (a, b), source = submitted(files, network_db)
    lib, source_id, version = source
    assert service.approve_with_result(a, lib, source_id, version)["effective"] is False
    assert service.approve_with_result(b, lib, source_id, version)["effective"] is True

    response = reject(files, b, lib, source_id, version, "迟到的意见")
    assert response.status_code == 409, response.text
    assert response.json()["type"].endswith("invalid-source-state")
    approval = service.source_approval(lib, source_id, version)
    assert approval["effective"] is True and set(approval["network_ids"]) == {a, b}
    assert [mapping["status"] for mapping in service.list_mappings(b)] == ["approved"]
    assert service.source_rejection(lib, source_id) is None


def test_api_rejection_survives_a_same_name_upload_and_leaving(files, network_db):
    service, (a, b), source = submitted(files, network_db)
    lib, source_id, version = source
    rejection = reject(files, a, lib, source_id, version, "来源不可信").json()

    # The same content again under the same name is a new round and does not clear the decision;
    # the round before the rejection is still the one the decision names.
    files.post(
        SOURCES.format(library_id=lib),
        params={"filename": "sample.md"},
        content=b"# Sample\n\nA synthetic observation.\n",
        headers=OCTET,
    )
    assert service.source_rejection(lib, source_id) == rejection
    assert attach_network(files, network_db).source_rejection(lib, source_id)["reason"] == "来源不可信"

    # The rejecting network leaving keeps the decision with its identity.
    service.remove_library(a, lib)
    assert service.source_rejection(lib, source_id) == rejection
