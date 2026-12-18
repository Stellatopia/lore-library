"""Independent publication statements on the original; no inference from upload order."""

import json

import pytest
from starlette.datastructures import Headers
from test_verified_agent import FIELDS, MEDIA, send

from lore_library import submission


def test_publisher_is_a_claim():
    header = Headers({"submission": "agent-verified", "content-type": MEDIA})
    _, _, _, origin = submission.check(
        header, json.dumps(FIELDS | {"publisher": "Issuer", "published_at": None}).encode()
    )
    assert origin["publisher"] == "Issuer"
    assert origin["published_at"] is None
    assert origin["verification"] == "unverified"


@pytest.mark.usefixtures("fresh")
def test_independent_publications(rigs):
    rig = rigs("publisher-test")
    lid = rig.library()["id"]
    first = FIELDS | {"publisher": "Issuer", "published_at": "2025-01-01", "origin": "Annual report"}
    second = FIELDS | {
        "publisher": "Regulator",
        "published_at": None,
        "origin": "Official notice",
        "scope": "season-pass holders",
        "valid_from": "2025-03-01",
        "basis": "Article 2",
    }
    a = send(rig, lid, first)
    b = send(rig, lid, second)
    assert a.status_code == b.status_code == 201
    assert a.json()["id"] != b.json()["id"]
    assert send(rig, lid, second).json()["id"] == b.json()["id"]
    assert send(rig, lid, first).json()["id"] == a.json()["id"]
    rig.restart()
    for response, fields in [(a, first), (b, second)]:
        data = rig.c.get(response.headers["location"] + "/provenance").json()
        assert data["publisher"] == fields["publisher"]
        assert data["published_at"] == fields["published_at"]
        assert data["scope"] == fields.get("scope") and data["valid_until"] is None
        assert data["verified_statements"] == 1 and data["verification"] == "unverified"
    for patch in [
        {"verification": "verified"},
        {"valid_until": "2020-01-01"},
        {"basis": ""},
        {"published_at": "2025-02-30"},
    ]:
        assert send(rig, lid, second | patch).status_code == 422
    tag = rig.c.get(a.headers["location"] + "/lifecycle").headers["etag"]
    assert rig.c.delete(a.headers["location"], headers={"if-match": tag}).is_success
    assert rig.c.get(a.headers["location"] + "/provenance").status_code == 404
    assert rig.c.get(b.headers["location"] + "/provenance").json()["publisher"] == "Regulator"
