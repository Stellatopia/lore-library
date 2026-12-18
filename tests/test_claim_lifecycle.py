"""Check parsed claims at the actual HTTP publication and replay boundary."""

import base64

import pytest
from test_evidence_withdrawal import remove, state_of
from test_intake import JSONL, digest, listed
from test_verified_agent import MEDIA


def submit(rig, lid, original, *locators):
    return rig.c.post(
        rig.url(lid) + "/sources",
        params={"filename": "annual.jsonl"},
        json={
            "original": base64.b64encode(original).decode(),
            "sha256": digest(original),
            "save": True,
            "statements": [{"locator": loc, "claimed_text": "-1234.50"} for loc in locators],
        },
        headers={"content-type": MEDIA, "submission": "agent-verified"},
    )


AMOUNT = {"kind": "jsonl", "key": "amount", "line": 1}


@pytest.mark.usefixtures("fresh")
def test_denial_before_commit_and_dedup(rigs):
    rig = rigs("claims-dedup")
    lid = rig.library()["id"]
    initial = state_of(rig, lid)
    conflict = AMOUNT | {"start_line": 2}
    assert submit(rig, lid, JSONL, AMOUNT, conflict).status_code == 422
    assert not listed(rig, lid)
    assert state_of(rig, lid) == initial
    created = submit(rig, lid, JSONL, AMOUNT)
    assert created.status_code == 201, created.text
    assert created.headers["verified-statements"] == "1"
    saved = state_of(rig, lid)
    assert submit(rig, lid, JSONL, conflict).status_code == 422
    assert submit(rig, lid, JSONL, AMOUNT).json()["id"] == created.json()["id"]
    assert state_of(rig, lid) == saved
    remove(rig, lid, created.json())
    final = state_of(rig, lid)
    assert submit(rig, lid, JSONL, AMOUNT).status_code == 409
    assert submit(rig, lid, JSONL, conflict).status_code == 422
    assert not listed(rig, lid)
    assert state_of(rig, lid) == final


@pytest.mark.usefixtures("fresh")
def test_invalid_sibling_is_not_verified(rigs):
    rig = rigs("claims-special")
    lid = rig.library()["id"]
    initial = state_of(rig, lid)
    bad = b'{"amount":-1234.50,"unused":NaN}\n'
    assert submit(rig, lid, bad, AMOUNT).status_code == 422
    assert not listed(rig, lid)
    assert state_of(rig, lid) == initial
