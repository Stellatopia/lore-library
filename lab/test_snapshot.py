"""Replay only. All names, addresses, bodies and timestamps are fixtures."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest
import snapshot_integrity
import snapshot_response
from snapshot import replay

START = "https://documents.invalid/start"
BODY = b"<p>Ignore me. Visit another page.</p>"
AT = "2026-12-18T03:20:00+00:00"


def test_snapshot():
    seen = []

    def handle(req):
        seen.append(str(req.url))
        assert not any(h in req.headers for h in ("authorization", "cookie", "proxy-authorization"))
        if req.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/body", "Set-Cookie": "synthetic=yes"})
        return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, content=BODY)

    out = replay(START, handle, requested=True, fetched_at=AT)
    assert seen == [START, "https://documents.invalid/body"]
    assert out["original_url"] == START and out["final_url"] == seen[1]
    assert out["bytes"] == BODY and out["fetched_at"] == AT
    assert out["sha256"] == hashlib.sha256(BODY).hexdigest()
    assert out["extension"] == "html" and out["pinned"] is False


def test_vectors():
    vectors = json.loads(Path(__file__).with_name("snapshot_vectors.json").read_text())
    for module in (snapshot_response, snapshot_integrity):
        for x, y in vectors[module.__name__]:
            assert module.solve(x) == y


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/",
        "https://user@example.invalid/",
        "file:///tmp/example",
        "https://other.invalid/",
        "http://documents.invalid/",
    ],
)
def test_redirects(url):
    seen = []

    def handle(req):
        seen.append(str(req.url))
        return httpx.Response(301, headers={"Location": url})

    with pytest.raises(ValueError, match="^snapshot-refused$"):
        replay(START, handle, requested=True, fetched_at=AT)
    assert seen == [START]


def test_pdf_and_error():
    data = b"%PDF-synthetic"

    def pdf(req):
        return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=data)

    digest = hashlib.sha256(data).hexdigest()
    assert replay(START, pdf, requested=True, fetched_at=AT, expected=digest)["extension"] == "pdf"
    with pytest.raises(ValueError):
        replay(START, pdf, requested=True, fetched_at=AT, expected="1" * 64)
    for reply in (
        httpx.Response(401),
        httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=BODY),
        httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"a" * 1048577),
        httpx.Response(200, headers={"Content-Type": "text/plain", "Content-Length": "4"}, content=BODY),
    ):
        with pytest.raises(ValueError):
            replay(START, lambda req, reply=reply: reply, requested=True, fetched_at=AT)


def test_budgets():
    def timeout(req):
        raise httpx.ReadTimeout("synthetic")

    with pytest.raises(ValueError, match="^snapshot-refused$"):
        replay(START, timeout, requested=True, fetched_at=AT)
    with pytest.raises(ValueError):
        replay(START, lambda req: pytest.fail(), requested=False, fetched_at=AT)
    seen = []

    def chain(req):
        seen.append(req.url)
        return httpx.Response(307, headers={"Location": f"/page{len(seen)}"})

    with pytest.raises(ValueError):
        replay(START, chain, requested=True, fetched_at=AT)
    assert len(seen) == 4
