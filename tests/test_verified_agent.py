"""A synthetic external parser submits an original and its claims through HTTP."""

import base64
import json

import pytest
from test_intake import TEXT, digest, listed

CLAIM = {
    "locator": {"kind": "lines", "start_line": 3, "end_line": 3},
    "claimed_text": TEXT.decode().splitlines()[2],
}


MEDIA = "application/vnd.lore.agent+json"
FIELDS = {
    "original": base64.b64encode(TEXT).decode(),
    "sha256": digest(TEXT),
    "save": True,
    "statements": [CLAIM],
}


def send(rig, lid, data, mode="agent-verified", media=MEDIA):
    headers = {"content-type": media}
    if mode:
        headers["submission"] = mode
    return rig.c.post(
        rig.url(lid) + "/sources",
        params={"filename": "sample.md"},
        content=data if isinstance(data, bytes) else json.dumps(data).encode(),
        headers=headers,
    )


@pytest.mark.usefixtures("fresh")
def test_atomic_submission_and_retry(rigs):
    rig = rigs("agent-verified")
    lid = rig.library()["id"]
    first = send(rig, lid, FIELDS)
    assert first.status_code == 201, first.text
    assert first.headers["verified-statements"] == "1"
    assert first.headers["source-reused"] == "false"
    assert rig.c.get(first.headers["location"] + "/content").content == TEXT
    retry = send(rig, lid, FIELDS)
    assert retry.json()["id"] == first.json()["id"]
    assert retry.headers["source-reused"] == "true"
    assert send(rig, lid, FIELDS | {"statements": [dict(CLAIM, claimed_text="wrong")]}).status_code == 422
    assert len(listed(rig, lid)) == 1


@pytest.mark.usefixtures("fresh")
def test_no_partial_publication(rigs):
    rig = rigs("agent-denial")
    lid = rig.library()["id"]
    for data in [{k: v for k, v in FIELDS.items() if k != drop} for drop in FIELDS] + [
        FIELDS | {"statements": [CLAIM, dict(CLAIM, claimed_text="wrong")]},
        FIELDS | {"sha256": "0" * 64},
        FIELDS | {"save": False},
        FIELDS | {"original": "!!"},
        FIELDS | {"statements": [dict(CLAIM, locator={"kind": []})]},
        json.dumps(FIELDS).replace('"save": true', '"save":false,"save":true').encode(),
        FIELDS | {"other": True},
    ]:
        res = send(rig, lid, data)
        assert res.status_code == 422, res.text
        assert "wrong" not in res.text
    for mode in [None, "agent", "direct"]:
        assert send(rig, lid, FIELDS, mode).status_code == 422
    assert send(rig, lid, FIELDS, media="application/octet-stream").status_code == 422
    assert send(rig, lid, b"x" * 1_500_001).status_code == 413
    assert not listed(rig, lid)
