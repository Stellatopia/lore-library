"""MAC-DAY-1218 M15 (LL #59): a broken response never hands the caller a traceback.

An in-memory stand-in replaces ``urlopen``; nothing listens on a port. Lead measured ``KeyError``
for ``classify(503, b'{}')`` and for a body holding only ``detail``, a ``RecursionError`` for an
array nested about twelve thousand deep, and no stable receipt from the command line.
"""

import io
import json
from urllib.error import HTTPError, URLError

import pytest
import query
from query import EXIT_FAILED, EXIT_INDEX, EXIT_OK, EXIT_UNAVAILABLE, QueryError

LIBRARY = "00000000-0000-0000-0000-00000000aa15"
DEEP = b"[" * 12000 + b"]" * 12000
SECRET = "synthetic-private-detail-7f3a"
ROOT = f"/v1/libraries/{LIBRARY}"


class Reply:
    """A successful response carrying ``body``."""

    def __init__(self, body):
        self.body = body
        self.closed = False

    def read(self, *args):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True


class Failure(HTTPError):
    """A failed response whose body is ``body``; it records whether it was closed."""

    def __init__(self, code, body):
        self.stream = io.BytesIO(body)
        super().__init__(ROOT + "/search", code, "Synthetic failure", {}, self.stream)
        self.was_closed = False

    def close(self):
        self.was_closed = True
        self.stream.close()


def serving(monkeypatch, reply):
    """Make the companion's one request return ``reply`` or raise it."""

    def urlopen(request, timeout=None):
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(query, "urlopen", urlopen)


def run_cli(monkeypatch, capsys, reply):
    serving(monkeypatch, reply)
    code = query.main(["65000", LIBRARY, "marker", "beacon"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# -- classify: a type that cannot be read falls back to the status --------------------------------


@pytest.mark.parametrize(
    "status, body, kind",
    [
        (503, b"{}", "runtime-unavailable"),
        (503, json.dumps({"detail": SECRET}).encode(), "runtime-unavailable"),
        (503, json.dumps({"type": None}).encode(), "runtime-unavailable"),
        (503, json.dumps({"type": 5}).encode(), "runtime-unavailable"),
        (
            503,
            json.dumps({"type": ["urn:lorelibrary:problem:index-missing"]}).encode(),
            "runtime-unavailable",
        ),
        (503, b"null", "runtime-unavailable"),
        (503, b"[]", "runtime-unavailable"),
        (503, DEEP, "runtime-unavailable"),
        (503, b"\xff\xfe", "runtime-unavailable"),
        (503, ("<html>" + SECRET + "</html>").encode(), "runtime-unavailable"),
        (503, b"", "runtime-unavailable"),
        (503, json.dumps({"type": "urn:other:problem:index-missing"}).encode(), "runtime-unavailable"),
        (409, b"{}", "index-missing"),
        (409, json.dumps({"detail": SECRET}).encode(), "index-missing"),
        (409, DEEP, "index-missing"),
        (500, b"{}", "request-failed"),
        (502, json.dumps({"detail": SECRET}).encode(), "request-failed"),
        (404, DEEP, "request-failed"),
        (422, b"\xff\xfe", "request-failed"),
    ],
)
def test_an_unreadable_problem_type_falls_back_to_the_status(status, body, kind):
    assert query.classify(status, body) == kind


def test_a_readable_problem_type_still_decides_first():
    prefix = "urn:lorelibrary:problem:"
    assert query.classify(503, json.dumps({"type": prefix + "index-missing"}).encode()) == "index-missing"
    assert query.classify(409, json.dumps({"type": prefix + "library-archived"}).encode()) == "request-failed"
    assert (
        query.classify(500, json.dumps({"type": prefix + "runtime-busy"}).encode()) == "runtime-unavailable"
    )
    assert query.classify(200, json.dumps({"type": prefix + "invalid-input"}).encode()) == "request-failed"


# -- the request function and the command ---------------------------------------------------------------


def test_a_failed_response_is_classified_and_closed(monkeypatch):
    failure = Failure(503, b"{}")
    serving(monkeypatch, failure)
    with pytest.raises(QueryError) as raised:
        query.fetch(65000)(ROOT + "/search", {"query": "marker"})
    assert (raised.value.kind, raised.value.status) == ("runtime-unavailable", 503)
    assert failure.was_closed


def test_a_failed_response_whose_body_cannot_be_read_is_still_classified(monkeypatch):
    class Unreadable(Failure):
        def read(self, *args):
            raise OSError("synthetic broken stream")

    failure = Unreadable(409, b"{}")
    serving(monkeypatch, failure)
    with pytest.raises(QueryError) as raised:
        query.fetch(65000)(ROOT + "/search", {"query": "marker"})
    assert (raised.value.kind, raised.value.status) == ("index-missing", 409)
    assert failure.was_closed


@pytest.mark.parametrize(
    "body",
    [
        DEEP,
        b"\xff\xfe",
        b"",
        b"{not json",
        b'{"' + SECRET.encode() + b'": 1,}',
    ],
)
def test_a_successful_status_with_unusable_json_is_a_failed_request(monkeypatch, body):
    serving(monkeypatch, Reply(body))
    with pytest.raises(QueryError) as raised:
        query.fetch(65000)(ROOT + "/search", {"query": "marker"})
    assert raised.value.kind == "request-failed"  # not an unreachable service, not an empty result
    # Raised from nothing: a traceback would not show the decoder's error, and its text is not kept.
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True
    assert SECRET not in str(raised.value)


def test_json_that_is_valid_but_not_a_search_reply_is_refused_later_not_here(monkeypatch, capsys):
    # Reading the body is all this layer does; what the reply means is checked by the query.
    serving(monkeypatch, Reply(json.dumps({"hits": "not-a-list"}).encode()))
    assert query.fetch(65000)(ROOT + "/search", {"query": "marker"}) == {"hits": "not-a-list"}
    got, out, err = run_cli(monkeypatch, capsys, Reply(json.dumps({"hits": "not-a-list"}).encode()))
    assert (got, json.loads(out), err) == (EXIT_FAILED, {"error": "request-failed", "http_status": None}, "")


@pytest.mark.parametrize(
    "code, body, exit_code, kind",
    [
        (409, b"{}", EXIT_INDEX, "index-missing"),
        (409, DEEP, EXIT_INDEX, "index-missing"),
        (503, b"{}", EXIT_UNAVAILABLE, "runtime-unavailable"),
        (503, json.dumps({"detail": SECRET}).encode(), EXIT_UNAVAILABLE, "runtime-unavailable"),
        (500, b"{}", EXIT_FAILED, "request-failed"),
        (
            409,
            json.dumps({"type": "urn:lorelibrary:problem:library-archived"}).encode(),
            EXIT_FAILED,
            "request-failed",
        ),
    ],
)
def test_the_command_prints_one_stable_line_and_exits_with_its_code(
    monkeypatch, capsys, code, body, exit_code, kind
):
    got, out, err = run_cli(monkeypatch, capsys, Failure(code, body))
    assert got == exit_code
    assert out == json.dumps({"error": kind, "http_status": code}) + "\n"
    assert err == ""  # no traceback
    assert SECRET not in out


def test_a_successful_status_with_unusable_json_exits_as_a_failed_request(monkeypatch, capsys):
    for body in (DEEP, b"\xff\xfe", b"{not json"):
        got, out, err = run_cli(monkeypatch, capsys, Reply(body))
        assert (got, out, err) == (
            EXIT_FAILED,
            json.dumps({"error": "request-failed", "http_status": None}) + "\n",
            "",
        )


def test_an_unreachable_service_and_an_empty_result_keep_their_meaning(monkeypatch, capsys):
    got, out, err = run_cli(monkeypatch, capsys, URLError("connection refused"))
    assert (got, json.loads(out), err) == (
        EXIT_UNAVAILABLE,
        {"error": "service-unreachable", "http_status": None},
        "",
    )
    empty = json.dumps({"hits": []}).encode()
    got, out, err = run_cli(monkeypatch, capsys, Reply(empty))
    assert (got, json.loads(out), err) == (EXIT_OK, {"path": "empty", "reference": None}, "")


def test_the_request_target_and_timeout_are_unchanged(monkeypatch):
    seen = []

    def urlopen(request, timeout=None):
        seen.append((request.full_url, request.get_method(), timeout, request.data))
        return Reply(json.dumps({"hits": []}).encode())

    monkeypatch.setattr(query, "urlopen", urlopen)
    assert query.main(["65000", LIBRARY, "marker", "beacon"]) == EXIT_OK
    url, method, timeout, data = seen[0]
    assert url == f"http://127.0.0.1:65000{ROOT}/search"
    assert (method, timeout) == ("POST", 60)
    assert json.loads(data) == {"query": "marker"}
