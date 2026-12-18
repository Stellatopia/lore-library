"""No network: time and HTTP are simulated at the boundary."""

from unittest.mock import patch

import httpx
import pytest
from snapshot import replay
from test_snapshot import AT, START


def test_cycle_stops_before_repeat():
    seen = []

    def handle(request):
        seen.append(str(request.url))
        if len(seen) < 3:
            target = "/two" if len(seen) == 1 else "/start"
            return httpx.Response(302, headers={"location": target})
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"must not be read")

    with pytest.raises(ValueError, match="^snapshot-refused$"):
        replay(START, handle, requested=True, fetched_at=AT)
    assert seen == [START, START.replace("start", "two")]


@pytest.mark.parametrize(
    "header,data",
    [
        ("text/html; charset=utf-8; charset=gbk", b"x"),
        ("text/plain; charset=gbk", b"x"),
        ("text/plain", b"\xff"),
        ("text/html; charset=utf-8", b"\xff"),
    ],
)
def test_conflicting_encoding(header, data):
    with pytest.raises(ValueError, match="^snapshot-refused$"):
        replay(
            START,
            lambda _: httpx.Response(200, headers={"Content-Type": header}, content=data),
            requested=True,
            fetched_at=AT,
        )


@pytest.mark.parametrize("total", [14999, 15000, 15001])
def test_budget_includes_final_response(total):
    clock = [0]

    def handle(request):
        if request.url.path == "/start":
            clock[0] = 4_000_000_000
            return httpx.Response(302, headers={"Location": "/two"})
        if request.url.path == "/two":
            clock[0] = 8_000_000_000
            return httpx.Response(302, headers={"Location": "/three"})
        if request.url.path == "/three":
            clock[0] = 12_000_000_000
            return httpx.Response(302, headers={"Location": "/four"})
        assert request.extensions["timeout"]["read"] == 3
        clock[0] = total * 1_000_000
        return httpx.Response(200, headers={"Content-Type": "text/plain; charset=UTF-8"}, content=b"ok")

    with patch("snapshot.monotonic_ns", side_effect=lambda: clock[0]):
        if total < 15000:
            assert replay(START, handle, requested=True, fetched_at=AT)["bytes"] == b"ok"
        else:
            with pytest.raises(ValueError, match="^snapshot-refused$"):
                replay(START, handle, requested=True, fetched_at=AT)


def test_slow_single_attempt_is_discarded():
    clock = [0]

    def handle(_):
        clock[0] = 5_001_000_000
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"late")

    with (
        patch("snapshot.monotonic_ns", side_effect=lambda: clock[0]),
        pytest.raises(ValueError, match="^snapshot-refused$"),
    ):
        replay(START, handle, requested=True, fetched_at=AT)


def test_vectors_budget_and_media():
    import json
    from pathlib import Path

    import snapshot_budget
    import snapshot_media

    vectors = json.loads(Path(__file__).with_name("limit_vectors.json").read_text())
    for module in (snapshot_budget, snapshot_media):
        for item, expected in vectors[module.__name__]:
            assert module.solve(item) == expected
