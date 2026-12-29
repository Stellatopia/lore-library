"""F17-T06 (LIB-04/05/07/08): If-Match handling and concurrent writes from one revision."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest
from fastapi import Request

from conftest import PREFIX, assert_etag, assert_library, assert_problem
from lore_library import app
from lore_library.problems import Problem

COMMANDS = ("patch", "archive", "restore")


def _send(libraries, method, path, body=None, if_match=None):
    headers = {} if if_match is None else {"If-Match": if_match}
    suffix = path if method == "patch" else path + "/" + method
    verb = "PATCH" if method == "patch" else "POST"
    return libraries.c.request(verb, suffix, json=body if method == "patch" else None, headers=headers)


def _request_with_if_match(value):
    """A real request whose header carries ``value`` verbatim."""
    return Request({"type": "http", "headers": [(b"if-match", value.encode("latin-1"))]})


@pytest.mark.parametrize(
    "value",
    # HTTP transport rejects/normalizes outer header whitespace before API validation.
    # Exercise malformed field values that reach the application, including whitespace inside the tag.
    ["1", 'W/"1"', '"1", "1"', '"1", "2"', "*", '"0"', '"abc"', '""', '" 1"', '"1 "', '"01"', '"-1"'],
)
def test_precondition_rejects_a_malformed_if_match(value):
    with pytest.raises(Problem) as refused:
        app.precondition(_request_with_if_match(value))
    assert refused.value.kind == "invalid-input"


@pytest.mark.parametrize("method", COMMANDS)
def test_malformed_if_match_is_invalid_input(libraries, method):
    created = libraries.create(PREFIX + "malformed", "orig").json()
    r = _send(libraries, method, f"/v1/libraries/{created['id']}", {"name": PREFIX + "renamed"}, '"abc"')
    assert_problem(r, 422)
    assert libraries.row(created["id"])[1:5] == (created["name"], "orig", "active", 1)


@pytest.mark.parametrize("method", COMMANDS)
def test_missing_if_match(libraries, method):
    created = libraries.create(PREFIX + "precondition", "orig").json()
    r = _send(libraries, method, f"/v1/libraries/{created['id']}", {"name": PREFIX + "renamed"})
    assert_problem(r, 428)
    assert libraries.row(created["id"])[1:5] == (created["name"], "orig", "active", 1)


@pytest.mark.parametrize(
    ("method", "body", "etag"),
    [
        ("patch", {"name": "nope"}, '"1"'),
        ("patch", {"name": "nope"}, '"3"'),
        ("archive", None, '"1"'),
        ("restore", None, '"1"'),
        ("restore", None, '"3"'),
    ],
)
def test_stale_and_future_revisions_are_rejected(libraries, method, body, etag):
    created = libraries.create(PREFIX + "stale").json()
    path = f"/v1/libraries/{created['id']}"
    r = _send(libraries, "patch", path, {"name": PREFIX + "stale-1"}, '"1"')
    assert r.status_code == 200 and r.json()["revision"] == 2
    r = _send(libraries, method, path, body, etag)
    assert_problem(r, 412)
    row = libraries.row(created["id"])
    assert row[1:5] == (PREFIX + "stale-1", None, "active", 2)
    # The current ETag from GET authorizes the next change.
    assert_etag(libraries.c.get(path), 2)
    r = _send(libraries, "archive", path, None, '"2"')
    assert r.status_code == 200 and r.json()["revision"] == 3


def test_invalid_input_stale_and_state_conflict_precedence(libraries):
    created = libraries.create(PREFIX + "order").json()
    path = f"/v1/libraries/{created['id']}"
    assert _send(libraries, "archive", path, None, '"1"').status_code == 200
    assert_problem(_send(libraries, "patch", path, {"name": PREFIX + "x"}, '"2"'), 409)
    # Stale precedes the state conflict.
    assert_problem(_send(libraries, "patch", path, {"name": PREFIX + "x"}, '"1"'), 412)
    # Invalid input is rejected before the stale precondition.
    assert_problem(_send(libraries, "patch", path, {"name": "   "}, '"1"'), 422)
    assert_problem(_send(libraries, "patch", path, {"name": "   "}, "bad"), 422)
    assert libraries.row(created["id"])[3:5] == ("archived", 2)


def _race(libraries, requests):
    """Send two requests at once through separate connections; returns responses in input order."""
    barrier = Barrier(2)

    def send(request):
        method, path, body, etag = request
        with httpx.Client(base_url=libraries.c.base_url, timeout=15.0) as c:
            barrier.wait(timeout=10)
            headers = {"If-Match": etag}
            suffix = path if method == "PATCH" else f"{path}/{method.lower()}"
            verb = "PATCH" if method == "PATCH" else "POST"
            return c.request(verb, suffix, json=body, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(send, requests))


@pytest.mark.parametrize("second", ["rename", "archive", "restore"])
def test_concurrent_writers_from_one_revision_change_state_exactly_once(libraries, second):
    for round_ in range(4):
        created = libraries.create(PREFIX + f"race-{round_}", "orig").json()
        path = f"/v1/libraries/{created['id']}"
        revision = 1
        if second == "restore":
            assert _send(libraries, "archive", path, None, '"1"').status_code == 200
            revision = 2
        rename = ("PATCH", path, {"name": PREFIX + f"race-{round_}-renamed"}, f'"{revision}"')
        other = {
            "rename": ("PATCH", path, {"description": "changed"}),
            "archive": ("ARCHIVE", path, None),
            "restore": ("RESTORE", path, None),
        }[second]
        first = (*other, f'"{revision}"') if second == "restore" else rename
        requests = [first, (*other, f'"{revision}"')]
        responses = _race(libraries, requests)
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [200, 412], [(r.status_code, r.text) for r in responses]
        loser = next(r for r in responses if r.status_code == 412)
        assert loser.headers["content-type"].startswith("application/problem+json")
        assert loser.json()["type"] == "urn:lorelibrary:problem:stale-revision"

        # Exactly one actual state change: one revision, the winner's effect, none of the loser's.
        winner_index = next(i for i, r in enumerate(responses) if r.status_code == 200)
        if second == "restore":
            status = "active"  # both competing commands restore the same archived library
        else:
            status = "archived" if second == "archive" and winner_index == 1 else "active"
        final = libraries.c.get(path).json()
        assert_etag(responses[winner_index], revision + 1)
        assert_library(final, id=created["id"], revision=revision + 1, status=status)
        renamed = second != "restore" and winner_index == 0
        assert final["name"] == (PREFIX + f"race-{round_}-renamed" if renamed else created["name"])
        assert final["description"] == ("changed" if second == "rename" and winner_index == 1 else "orig")
        row = libraries.row(created["id"])
        assert (row[1], row[2], row[3], row[4]) == (
            final["name"],
            final["description"],
            final["status"],
            final["revision"],
        )
