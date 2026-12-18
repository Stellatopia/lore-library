"""A delayed retry must not undo a withdrawal or create a fresh edition."""

import pytest
from test_evidence_withdrawal import remove, state_of
from test_intake import TEXT, listed, upload
from test_verified_agent import FIELDS, send


@pytest.mark.usefixtures("fresh")
def test_submission_has_one_lifecycle(rigs):
    rig = rigs("join-intake")
    lid = rig.library()["id"]
    source = send(rig, lid, FIELDS)
    assert source.status_code == 201
    revision = state_of(rig, lid)
    assert send(rig, lid, FIELDS).json()["id"] == source.json()["id"]
    assert revision == state_of(rig, lid)
    remove(rig, lid, source.json())
    withdrawn = state_of(rig, lid)
    again = send(rig, lid, FIELDS)
    assert again.status_code == 409
    assert source.json()["id"] not in again.text
    assert not listed(rig, lid)
    assert state_of(rig, lid) == withdrawn
    # Owner upload is an independent source; the old identity remains withdrawn.
    explicit = upload(rig, lid, "same.md", TEXT)
    assert explicit.status_code == 201
    assert explicit.json()["id"] != source.json()["id"]
    assert send(rig, lid, FIELDS).json()["id"] == explicit.json()["id"]
