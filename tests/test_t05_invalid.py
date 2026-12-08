"""F17-T05 (LIB-02/06/08): invalid input and error contracts; no mutation on rejection."""

import json
import urllib.parse
import uuid

import pytest

from conftest import PREFIX, assert_library, assert_problem

ASTRAL = "\U0001d11e"  # MUSICAL SYMBOL G CLEF: one code point outside the BMP
UNKNOWN_HEADERS = {"If-Match": '"1"'}


def _count(libraries):
    return libraries.conn.execute("SELECT count(*) FROM library").fetchone()[0]


def test_invalid_uuid_is_invalid_input(libraries):
    existing = libraries.create(PREFIX + "uuid-target").json()
    for path in ("not-a-uuid", "123", "00000000-0000-0000-0000-00000000000", f"{existing['id']}x"):
        assert_problem(libraries.c.get(f"/v1/libraries/{path}"), 422)
        assert_problem(
            libraries.c.patch(f"/v1/libraries/{path}", json={"name": PREFIX + "x"}, headers=UNKNOWN_HEADERS),
            422,
        )
        assert_problem(libraries.c.post(f"/v1/libraries/{path}/archive", headers=UNKNOWN_HEADERS), 422)
        assert_problem(libraries.c.post(f"/v1/libraries/{path}/restore", headers=UNKNOWN_HEADERS), 422)


def test_unknown_valid_uuid_is_not_found(libraries):
    unknown = str(uuid.uuid4())
    assert_problem(libraries.c.get(f"/v1/libraries/{unknown}"), 404)
    for method, suffix, etag in (
        ("patch", "", '"1"'),
        ("patch", "", '"9"'),
        ("post", "/archive", '"1"'),
        ("post", "/restore", '"1"'),
    ):
        body = {"name": PREFIX + "x"} if method == "patch" else None
        r = libraries.c.request(
            method.upper(), f"/v1/libraries/{unknown}{suffix}", headers={"If-Match": etag}, json=body
        )
        assert_problem(r, 404)
    assert libraries.row(unknown) is None


def test_invalid_uuid_with_invalid_body_and_precondition(libraries):
    # Invalid input is rejected regardless of the other parts of the request.
    assert_problem(
        libraries.c.patch("/v1/libraries/not-a-uuid", json={"name": "   "}, headers=UNKNOWN_HEADERS), 422
    )
    assert_problem(
        libraries.c.patch("/v1/libraries/not-a-uuid", json={"name": "x"}, headers={"If-Match": "*"}), 422
    )


@pytest.mark.parametrize(
    "body",
    [
        {"name": "   "},
        {"name": ""},
        {"name": "\t\n"},
        {"name": "x" * 120 + "  x"},
        {"name": "a\0b"},
        {"name": None},
        {"name": 7},
        {"name": ["a"]},
        {"description": "d" * 2001},
        {"description": "d\0"},
        {"description": 5},
        {"description": ["d"]},
        {},
        [],
        "library",
        {"name": "ok", "status": "archived"},
        {"name": "ok", "revision": 2},
        {"name": "ok", "id": "00000000-0000-0000-0000-000000000001"},
        {"name": "ok", "created_at": "2026-01-01T00:00:00Z"},
        {"name": "ok", "updated_at": "2026-01-01T00:00:00Z"},
        {"name": "ok", "owner": "someone"},
    ],
)
def test_invalid_create(libraries, body):
    before = _count(libraries)
    assert_problem(libraries.c.post("/v1/libraries", json=body), 422)
    assert _count(libraries) == before


@pytest.mark.parametrize(
    ("body", "name", "description"),
    [
        ({"name": "x" * 120}, "x" * 120, None),
        ({"name": " \t" + "x" * 120 + "\n "}, "x" * 120, None),
        ({"name": ASTRAL * 120}, ASTRAL * 120, None),
        ({"name": PREFIX + "d", "description": "d" * 2000}, PREFIX + "d", "d" * 2000),
        ({"name": PREFIX + "d", "description": "\0"}, None, None),  # NUL is rejected
    ],
)
def test_create_name_and_description_boundaries(libraries, body, name, description):
    r = libraries.c.post("/v1/libraries", json=body)
    if name is None:
        assert_problem(r, 422)
        return
    assert r.status_code == 201, r.text
    assert_library(r.json(), name=name, description=description)


def test_description_is_not_trimmed_and_null_is_allowed(libraries):
    assert libraries.create(PREFIX + "d", "  padded  ").json()["description"] == "  padded  "
    assert libraries.create(PREFIX + "d", "").json()["description"] == ""
    assert libraries.create(PREFIX + "d", None).json()["description"] is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"status": "archived"},
        {"id": "00000000-0000-0000-0000-000000000001"},
        {"revision": 5},
        {"created_at": "2026-01-01T00:00:00Z"},
        {"updated_at": "2026-01-01T00:00:00Z"},
        {"owner": "x"},
        {"name": None},
        {"name": "   "},
        {"name": "x" * 121},
        {"name": "a\0"},
        {"description": "d" * 2001},
        None,
        [],
        "x",
    ],
)
def test_invalid_patch_leaves_library_unchanged(libraries, body):
    created = libraries.create(PREFIX + "patch-invalid", "orig").json()
    url = f"/v1/libraries/{created['id']}"
    before = libraries.c.get(url).json()
    content = None if body is None else json.dumps(body)
    assert_problem(libraries.c.patch(url, content=content, headers=UNKNOWN_HEADERS), 422)
    assert libraries.c.get(url).json() == before
    assert libraries.row(created["id"])[1:5] == (created["name"], "orig", "active", 1)


@pytest.mark.parametrize(
    "content",
    [b'{"name": ', b'{"name": "a",}', b"not json", b"", b'{"name": "a"} {"name": "b"}', b"\xff\xfe"],
)
def test_malformed_json(libraries, content):
    before = _count(libraries)
    headers = {"Content-Type": "application/json"}
    assert_problem(libraries.c.post("/v1/libraries", content=content, headers=headers), 400)
    created = libraries.create(PREFIX + "malformed-target").json()
    url = f"/v1/libraries/{created['id']}"
    assert_problem(libraries.c.patch(url, content=content, headers={**headers, **UNKNOWN_HEADERS}), 400)
    assert _count(libraries) == before + 1
    assert libraries.c.get(url).json()["name"] == created["name"]


def test_unsupported_media_types(libraries):
    before = _count(libraries)
    for content, content_type in (
        (b"name=x", "text/plain"),
        (b"name=x", "application/x-www-form-urlencoded"),
        (b'{"name": "a"}', "text/plain"),
    ):
        r = libraries.c.post("/v1/libraries", content=content, headers={"Content-Type": content_type})
        assert r.status_code == 422, r.text
        assert_problem(r, 422)
    assert _count(libraries) == before


@pytest.mark.parametrize(
    "params",
    [
        {"status": "bogus"},
        {"status": ""},
        {"status": "ACTIVE"},
        {"limit": 0},
        {"limit": 101},
        {"limit": -1},
        {"limit": "x"},
        {"limit": 1.5},
        {"limit": ""},
        {"offset": -1},
        {"offset": 2147483648},
        {"offset": "x"},
        {"offset": 0.5},
        {"offset": ""},
    ],
)
def test_invalid_list_parameters(libraries, params):
    assert_problem(libraries.c.get("/v1/libraries", params=params), 422)


def test_valid_list_boundaries(libraries):
    for params in (
        {"limit": 1},
        {"limit": 100},
        {"offset": 2147483647},
        {"status": "all"},
        {"status": "archived"},
    ):
        r = libraries.c.get("/v1/libraries", params=params)
        assert r.status_code == 200, r.text


def test_problems_are_typed_and_disclose_no_internals(libraries, run_dsn):
    password = urllib.parse.urlparse(run_dsn).password
    responses = [
        libraries.c.get("/v1/libraries/not-a-uuid"),
        libraries.c.get(f"/v1/libraries/{uuid.uuid4()}"),
        libraries.c.post("/v1/libraries", content=b"{"),
        libraries.c.get("/v1/libraries", params={"limit": 0}),
    ]
    for r in responses:
        problem = assert_problem(r, r.status_code)
        assert problem["type"].startswith("urn:lorelibrary:problem:")
        if "detail" in problem:
            assert isinstance(problem["detail"], str) and problem["detail"]
        if "instance" in problem:
            assert isinstance(problem["instance"], str) and problem["instance"]
        if password:
            assert password not in r.text
        assert "exception" not in r.text.lower()


def test_unknown_command_route_is_not_found(libraries):
    created = libraries.create(PREFIX + "route-target").json()
    url = f"/v1/libraries/{created['id']}"
    r = libraries.c.post(f"{url}/purge", headers=UNKNOWN_HEADERS)
    assert r.status_code == 404, r.text
    assert libraries.c.get(url).status_code == 200
