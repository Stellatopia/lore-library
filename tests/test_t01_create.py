"""F17-T01 (LIB-01/02/06): creation, stable identity, normalization, commit."""

import uuid

from conftest import PREFIX, assert_etag, assert_library, assert_matches_row


def test_duplicate_names_distinct_stable_ids(libraries):
    name = PREFIX + "Research"
    first = libraries.create(f"  {name}\t", "  kept as written  ")
    second = libraries.create(f" {name} ")
    assert first.headers["content-type"].startswith("application/json")
    for response in (first, second):
        assert_etag(response, 1)
        assert response.headers["Location"] == f"/v1/libraries/{response.json()['id']}"
        assert_library(response.json(), name=name, status="active", revision=1)
        assert isinstance(uuid.UUID(response.json()["id"]), uuid.UUID)
    a, b = first.json(), second.json()
    assert a["id"] != b["id"]
    assert a["description"] == "  kept as written  " and b["description"] is None
    for body in (a, b):
        read = libraries.c.get(f"/v1/libraries/{body['id']}")
        assert read.status_code == 200
        assert_etag(read, 1)
        assert_library(read.json(), id=body["id"], name=name, status="active", revision=1)
        # Committed state observed on a separate runtime connection.
        assert_matches_row(read.json(), libraries.row(body["id"]))


def test_omitted_description_defaults_to_null(libraries):
    response = libraries.create(PREFIX + "No description")
    assert response.json()["description"] is None
    assert libraries.row(response.json()["id"])[2] is None
