"""Importing a source from a public URL under the ``files`` storage (Issue 281).

Every test runs against a synthetic local HTTP server, real Git in temporary directories, no
database and no model. The four acceptance cases (a normal fetch, 404, a timeout, binary content)
ask the service the way a caller does; two more tests show an imported source listed, compiled and
asked about like a file source.
"""

import hashlib
import ipaddress
import re
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from library_tools import git

from files.files_tools import files_client, service  # noqa: F401 - the fixture, imported for pytest
from lore_library import frontmatter, source_url
from lore_library.clock import today
from lore_library.config import LEAST_UPLOAD_BYTES
from lore_library.sources import MAX_BYTES

REAL_ADDRESS_BLOCKED = source_url.address_blocked
BLOCKED_URL = "不允许导入内网或本机地址的 URL"

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
SOURCE_URL = SOURCES + "/url"
CONTENT = SOURCE + "/content"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
LEAVE = "全职员工每年享有十天年假，按入职日期折算。\n"
ATTENDANCE = "全职员工每个工作日工作八小时。\n"
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 32


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        try:
            self.answer()
        except (BrokenPipeError, ConnectionResetError):
            pass  # a timeout test closes the connection while the route is still sleeping

    def answer(self):
        route = self.server.routes.get(urlsplit(self.path).path)
        if route is None:
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if route["delay"]:
            time.sleep(route["delay"])
        body = route["body"]
        self.send_response(route["status"])
        self.send_header("Content-Type", route["media"])
        if route.get("location"):
            self.send_header("Location", route["location"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002 - the stdlib signature
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, routes):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.routes = routes


@contextmanager
def synthetic_server():
    """A local HTTP server with routes added by ``serve``."""
    server = _Server({})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, server.routes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def web(monkeypatch):
    # The synthetic server listens on loopback, which a real import refuses: these tests belong
    # to the fetch itself, so the address rule is turned off here; it has tests of its own below.
    monkeypatch.setattr(source_url, "address_blocked", lambda address: False)
    with synthetic_server() as (base, routes):
        yield base, routes


def serve(routes, path, body, *, status=200, media="text/markdown", delay=0.0, location=None):
    routes[path] = {
        "body": body,
        "status": status,
        "media": media,
        "delay": delay,
        "location": location,
    }


def made(client, name="handbook"):
    response = client.post(COLLECTION, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def import_url(client, library_id, url, **fields):
    return client.post(SOURCE_URL.format(library_id=library_id), json={"url": url, **fields})


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def where(client, library):
    return client.app.state.hub.path / library["path"]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---- the main path: a normal fetch is ingested with its URL and fetch time ---------------------


def test_a_url_is_fetched_and_ingested_with_its_url_and_fetch_time(files_client, web):
    base, routes = web
    serve(routes, "/docs/leave.md", LEAVE.encode("utf-8"))
    library = made(files_client)
    url = f"{base}/docs/leave.md"

    response = import_url(files_client, library["id"], url)

    assert response.status_code == 201, response.text
    source = response.json()
    body = LEAVE.encode("utf-8")
    assert source["id"] == source["sha256"] == sha256(body)
    assert source["filename"] == "leave.md"
    assert source["format"] == "md" and source["type"] == "articles"
    assert source["path"].startswith("raw/articles/") and source["line_count"] == 1
    assert source["version"] == 2  # the create commit is revision 1, the ingest one is 2
    assert response.headers["location"].endswith(f"/sources/{sha256(body)}")

    root = where(files_client, library)
    raw = root / source["path"]
    text = raw.read_text(encoding="utf-8")
    head, stored_body = frontmatter.split(text)
    fields = frontmatter.load(head)
    assert fields["source"] == url
    assert fields["lore_url"] == url
    assert fields["tags"] == ["url"]
    assert fields["ingested"] == today().isoformat()
    assert re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", fields["lore_fetched_at"])
    assert stored_body == LEAVE
    assert git("status", "--porcelain", cwd=root) == ""
    subject = git("log", "-1", "--format=%s", cwd=root).strip()
    assert subject.startswith("ingest: ")

    listed = files_client.get(SOURCES.format(library_id=library["id"])).json()["items"]
    assert [item["path"] for item in listed] == [source["path"]]
    read = files_client.get(CONTENT.format(library_id=library["id"], source_id=source["id"]))
    assert read.status_code == 200, read.text
    assert read.text == LEAVE

    # The same URL again is the existing dedup rule: 200, no new commit.
    before = files_client.app.state.libraries.get(library["id"]).revision()
    again = import_url(files_client, library["id"], url)
    assert again.status_code == 200, again.text
    assert again.json()["id"] == source["id"]
    library_open = files_client.app.state.libraries.get(library["id"])
    assert library_open.revision() == before
    assert len(files_client.get(SOURCES.format(library_id=library["id"])).json()["items"]) == 1


def test_the_bytes_of_a_url_share_the_dedup_rule_with_an_upload(files_client, web):
    base, routes = web
    serve(routes, "/attendance.md", ATTENDANCE.encode("utf-8"))
    library = made(files_client)
    imported = import_url(files_client, library["id"], f"{base}/attendance.md")
    assert imported.status_code == 201, imported.text

    uploaded = files_client.post(
        SOURCES.format(library_id=library["id"]),
        params={"filename": "other-name.md"},
        content=ATTENDANCE.encode("utf-8"),
        headers=OCTET_STREAM,
    )

    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["path"] == imported.json()["path"]
    assert len(files_client.get(SOURCES.format(library_id=library["id"])).json()["items"]) == 1


def test_a_url_without_an_extension_takes_one_from_its_content_type(files_client, web):
    base, routes = web
    serve(routes, "/policies/attendance", ATTENDANCE.encode("utf-8"), media="text/plain")
    library = made(files_client)

    response = import_url(files_client, library["id"], f"{base}/policies/attendance")

    assert response.status_code == 201, response.text
    source = response.json()
    assert source["filename"] == "attendance.md"
    assert source["path"].endswith("-attendance.md")
    # A filename given with the request stands in for the one derived from the URL.
    serve(routes, "/download", LEAVE.encode("utf-8"), media="text/markdown")
    named = import_url(files_client, library["id"], f"{base}/download", filename="annual-leave.md")
    assert named.status_code == 201, named.text
    assert named.json()["filename"] == "annual-leave.md"
    assert named.json()["path"].endswith("-annual-leave.md")


def test_a_pdf_url_is_ingested_like_a_pdf_upload(files_client, web):
    from test_pdf_extract import HELVETICA, pdf, text

    base, routes = web
    data = pdf(text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"])))
    serve(routes, "/report.pdf", data, media="application/pdf")
    library = made(files_client)

    response = import_url(files_client, library["id"], f"{base}/report.pdf")

    assert response.status_code == 201, response.text
    source = response.json()
    assert source["format"] == "pdf" and source["type"] == "papers"
    assert source["id"] == sha256(data)
    root = where(files_client, library)
    assert (root / "lore/originals" / f"{sha256(data)}.pdf").read_bytes() == data
    raw = (root / source["path"]).read_text(encoding="utf-8")
    head, _ = frontmatter.split(raw)
    fields = frontmatter.load(head)
    assert fields["source"] == f"{base}/report.pdf"
    assert fields["lore_url"] == f"{base}/report.pdf"
    assert "lore_fetched_at" in fields


# ---- the other three acceptance cases: 404, timeout, binary content ----------------------------


def test_a_url_that_answers_404_is_a_clear_problem(files_client, web):
    base, _routes = web
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"{base}/missing.md"

    response = import_url(files_client, library["id"], url)

    body = problem(response, 502, "source-unreachable")
    assert url in body["detail"]
    assert "404" in body["detail"]
    library_open = files_client.app.state.libraries.get(library["id"])
    assert library_open.revision() == before
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_a_url_that_does_not_answer_in_time_is_a_clear_timeout(files_client, web, monkeypatch):
    base, routes = web
    serve(routes, "/slow.md", LEAVE.encode("utf-8"), delay=0.8)
    monkeypatch.setattr(source_url, "FETCH_DEADLINE", 0.2)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"{base}/slow.md"

    response = import_url(files_client, library["id"], url)

    body = problem(response, 504, "source-fetch-timeout")
    assert url in body["detail"]
    assert "超时" in body["detail"]
    library_open = files_client.app.state.libraries.get(library["id"])
    assert library_open.revision() == before
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_an_unreachable_url_is_a_clear_problem(files_client, web):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}/gone.md"
    library = made(files_client)

    response = import_url(files_client, library["id"], url)

    body = problem(response, 502, "source-unreachable")
    assert url in body["detail"]
    assert body["detail"].strip()


@pytest.mark.parametrize(
    ("media", "body"),
    [
        ("image/png", PNG),
        ("application/octet-stream", PNG),
        ("text/plain", b"\xff\xfenot utf-8\x00"),
    ],
    ids=["content-type-image", "octet-stream-binary", "text-content-binary"],
)
def test_binary_content_is_refused_with_a_clear_problem(files_client, web, media, body):
    base, routes = web
    serve(routes, "/blob.md", body, media=media)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"{base}/blob.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 415, "unsupported-media-type")
    assert url in answered["detail"]
    library_open = files_client.app.state.libraries.get(library["id"])
    assert library_open.revision() == before
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_an_unsupported_extension_from_a_url_is_refused(files_client, web):
    base, routes = web
    serve(routes, "/page.html", b"<html>hello</html>\n", media="text/html")
    library = made(files_client)
    url = f"{base}/page.html"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 415, "unsupported-media-type")
    assert url in answered["detail"]


# ---- size limits and input validation -----------------------------------------------------------


def test_a_text_url_over_one_mib_is_refused_by_the_shared_limit(files_client, web):
    base, routes = web
    serve(routes, "/big.md", b"x" * (MAX_BYTES + 1), media="text/markdown")
    library = made(files_client)
    url = f"{base}/big.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 413, "source-too-large")
    assert url in answered["detail"]
    assert str(MAX_BYTES) in answered["detail"]
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_a_pdf_url_over_the_configured_limit_is_refused(tmp_path, monkeypatch, web):
    from test_pages_sources import pdf_of_size

    base, routes = web
    serve(routes, "/big.pdf", pdf_of_size(LEAST_UPLOAD_BYTES + 1), media="application/pdf")
    with service(monkeypatch, tmp_path, max_upload_bytes=LEAST_UPLOAD_BYTES) as client:
        library = made(client)
        url = f"{base}/big.pdf"

        response = import_url(client, library["id"], url)

        answered = problem(response, 413, "source-too-large")
        assert url in answered["detail"]
        assert str(LEAST_UPLOAD_BYTES) in answered["detail"]
        assert client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file.md",
        "file:///etc/passwd",
        "http:///missing-host.md",
        "http://user:pw@example.com/a.md",
    ],
    ids=["ftp", "file", "no-host", "credentials"],
)
def test_a_url_that_is_not_a_plain_http_address_is_refused(files_client, url):
    library = made(files_client)

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 422, "invalid-input")
    assert answered.get("detail")
    if "pw" not in url:
        assert url in answered["detail"]


def test_a_malformed_or_unknown_json_field_is_refused(files_client):
    library = made(files_client)
    bad = files_client.post(
        SOURCE_URL.format(library_id=library["id"]),
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    problem(bad, 400, "malformed-json")
    unknown = import_url(files_client, library["id"], "https://example.com/a.md", extra="x")
    problem(unknown, 422, "invalid-input")


# ---- loopback, private, link-local and other non-public hosts are refused --------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/handbook.md",
        "http://127.9.9.9/handbook.md",
        "http://0.0.0.0/handbook.md",
        "http://10.0.0.1/handbook.md",
        "http://172.16.0.1/handbook.md",
        "http://172.31.255.255/handbook.md",
        "http://192.168.1.10/handbook.md",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/handbook.md",
        "http://224.0.0.1/handbook.md",
        "http://[::1]/handbook.md",
        "http://[::]/handbook.md",
        "http://[fc00::1]/handbook.md",
        "http://[fd12:3456::1]/handbook.md",
        "http://[fe80::1]/handbook.md",
        "http://[::ffff:127.0.0.1]/handbook.md",
        "http://localhost/handbook.md",
        "http://LOCALHOST./handbook.md",
        "http://sub.localhost/handbook.md",
    ],
)
def test_a_loopback_private_or_link_local_url_is_refused(files_client, url):
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 422, "invalid-input")
    assert BLOCKED_URL in answered["detail"]
    assert url in answered["detail"]
    library_open = files_client.app.state.libraries.get(library["id"])
    assert library_open.revision() == before
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


@pytest.mark.parametrize(
    "addresses",
    [
        ["10.0.0.5"],
        ["172.16.1.9"],
        ["192.168.1.20"],
        ["169.254.169.254"],
        ["127.0.0.1"],
        ["::1"],
        ["fd00::10"],
        ["fe80::1"],
        ["93.184.216.34", "10.0.0.5"],
    ],
    ids=[
        "rfc1918-10",
        "rfc1918-172",
        "rfc1918-192",
        "link-local-metadata",
        "loopback-v4",
        "loopback-v6",
        "ula",
        "link-local-v6",
        "mixed-public-and-private",
    ],
)
def test_a_name_resolving_to_a_blocked_address_is_refused(files_client, monkeypatch, addresses):
    def resolve(host, port):
        return [ipaddress.ip_address(address) for address in addresses]

    monkeypatch.setattr(source_url, "resolved_addresses", resolve)
    library = made(files_client)
    url = "http://intranet.example/handbook.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 422, "invalid-input")
    assert BLOCKED_URL in answered["detail"]
    assert url in answered["detail"]
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


@pytest.mark.parametrize(
    "address",
    [
        "240.0.0.1",
        "255.255.255.255",
        "64:ff9b::7f00:1",
        "64:ff9b::808:808",
        "64:ff9b:1::1",
        "::127.0.0.1",
        "::7f00:1",
        "::ffff:0:127.0.0.1",
        "::ffff:0:8.8.8.8",
        "::ffff:10.0.0.5",
        "::ffff:127.0.0.1",
        "2002:7f00:1::1",
        "2002:808:808::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "fec0::1",
        "fec0:ffff::1",
        "2001:20::1",
        "2001:20:ffff::1",
        "2001:30::1",
        "2001:30:ffff::1",
        "192.88.99.1",
        "192.88.99.255",
    ],
    ids=[
        "reserved-v4",
        "broadcast-v4",
        "nat64-private",
        "nat64-public",
        "nat64-local-use",
        "ipv4-compatible-loopback",
        "ipv4-compatible-short-loopback",
        "ipv4-translated-private",
        "ipv4-translated-public",
        "ipv4-translated-rfc1918",
        "ipv4-mapped-loopback",
        "six-to-four-private",
        "six-to-four-public",
        "teredo",
        "site-local",
        "site-local-top",
        "orchidv2",
        "orchidv2-top",
        "dri",
        "dri-top",
        "six-to-four-relay-anycast",
        "six-to-four-relay-anycast-top",
    ],
)
def test_special_or_embedded_addresses_are_blocked(address):
    assert source_url.address_blocked(ipaddress.ip_address(address))


@pytest.mark.parametrize(
    "address",
    [
        "8.8.8.8",
        "1.1.1.1",
        "93.184.216.34",
        "2606:4700:4860::8888",
        "2620:fe::fe",
        "2001:4860:4860::8888",
        "2a00:1450:4001:81b::200e",
    ],
)
def test_public_addresses_are_not_blocked(address):
    assert not source_url.address_blocked(ipaddress.ip_address(address))


def test_a_name_that_does_not_resolve_is_unreachable(files_client, monkeypatch):
    def fail(host, port):
        raise socket.gaierror("nodename nor servname provided, or not known")

    monkeypatch.setattr(source_url, "resolved_addresses", fail)
    library = made(files_client)
    url = "http://nowhere.example/handbook.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "无法解析主机" in answered["detail"]


def test_a_redirect_is_followed_and_the_original_url_is_kept(files_client, web):
    base, routes = web
    serve(routes, "/old.md", b"", status=302, location="/docs/leave.md")
    serve(routes, "/docs/leave.md", LEAVE.encode("utf-8"))
    library = made(files_client)
    url = f"{base}/old.md"

    response = import_url(files_client, library["id"], url)

    assert response.status_code == 201, response.text
    source = response.json()
    assert source["filename"] == "leave.md"
    raw = (where(files_client, library) / source["path"]).read_text(encoding="utf-8")
    head, _ = frontmatter.split(raw)
    fields = frontmatter.load(head)
    assert fields["lore_url"] == url
    assert fields["source"] == url


def test_a_redirect_to_a_blocked_address_is_refused(files_client, web, monkeypatch):
    def allow_only_loopback(address):
        return REAL_ADDRESS_BLOCKED(address) and not address.is_loopback

    monkeypatch.setattr(source_url, "address_blocked", allow_only_loopback)
    base, routes = web
    serve(routes, "/go", b"", status=302, location="http://169.254.169.254/latest/meta-data/")
    library = made(files_client)

    response = import_url(files_client, library["id"], f"{base}/go")

    answered = problem(response, 422, "invalid-input")
    assert BLOCKED_URL in answered["detail"]
    assert "169.254.169.254" in answered["detail"]
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_a_redirect_to_another_scheme_is_unreachable(files_client, web):
    base, routes = web
    serve(routes, "/go", b"", status=302, location="file:///etc/passwd")
    library = made(files_client)
    url = f"{base}/go"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "重定向地址无效" in answered["detail"]


def test_more_than_five_redirects_is_a_clear_problem(files_client, web):
    base, routes = web
    serve(routes, "/loop.md", b"", status=302, location="/loop.md")
    library = made(files_client)
    url = f"{base}/loop.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "重定向超过 5 次" in answered["detail"]


# ---- the page entry ----------------------------------------------------------------------------


@pytest.fixture
def page_env(tmp_path, monkeypatch, web):
    from test_pages_actions import make_client

    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        yield client, library_id


def test_the_page_has_a_url_import_form_and_imports_into_the_source_page(page_env, web):
    from test_pages_actions import post

    client, library_id = page_env
    base, routes = web
    serve(routes, "/docs/leave.md", LEAVE.encode("utf-8"))
    url = f"{base}/docs/leave.md"

    library_page = client.get(f"/page/libraries/{library_id}")
    assert library_page.status_code == 200
    assert "从 URL 导入" in library_page.text
    assert f'action="/page/libraries/{library_id}/sources/url"' in library_page.text
    assert 'name="url"' in library_page.text

    response = post(
        client,
        f"/page/libraries/{library_id}/sources/url",
        data={
            "url": url,
            "type": "notes",
            "valid_from": "2026-01-01",
            "valid_until": "2027-12-31",
            "reason": "网页规定",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert "/view?" in location
    page = client.get(location)
    assert page.status_code == 200, page.text
    assert LEAVE.strip() in page.text
    assert url in page.text
    assert "2027-12-31" in page.text and "网页规定" in page.text

    listed = client.get(f"/page/libraries/{library_id}/sources")
    assert listed.status_code == 200
    assert "leave.md" in listed.text
    items = client.get(SOURCES.format(library_id=library_id)).json()["items"]
    assert len(items) == 1 and items[0]["path"].startswith("raw/notes/")


def test_the_page_shows_a_url_fetch_error_with_the_url_and_reason(page_env, web):
    from test_pages_actions import post

    client, library_id = page_env
    base, _routes = web
    url = f"{base}/missing.md"

    response = post(
        client,
        f"/page/libraries/{library_id}/sources/url",
        data={"url": url},
    )

    assert response.status_code == 502, response.text
    assert "source-unreachable" in response.text
    assert url in response.text
    assert "404" in response.text


def test_the_page_refuses_a_blocked_address_with_the_reason(tmp_path, monkeypatch):
    from test_pages_actions import make_client, post

    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        url = "http://169.254.169.254/latest/meta-data/"

        response = post(
            client,
            f"/page/libraries/{library_id}/sources/url",
            data={"url": url},
        )

        assert response.status_code == 422, response.text
        assert BLOCKED_URL in response.text
        assert url in response.text
        items = client.get(SOURCES.format(library_id=library_id)).json()["items"]
        assert items == []


# ---- listed, compiled and asked about like a file source ---------------------------------------


def test_an_imported_source_is_listed_and_compiled_like_a_file_source(tmp_path, monkeypatch, web):
    from test_wiki_generate import SLUG, ScriptedModel, plan_reply, write_reply

    base, routes = web
    serve(routes, "/attendance.md", ATTENDANCE.encode("utf-8"))
    model = ScriptedModel({})
    with service(monkeypatch, tmp_path, model=model) as client:
        library = made(client)
        imported = import_url(client, library["id"], f"{base}/attendance.md")
        assert imported.status_code == 201, imported.text
        path = imported.json()["path"]

        listed = client.get(SOURCES.format(library_id=library["id"])).json()["items"]
        assert [item["path"] for item in listed] == [path]

        model.replies = {"plan": plan_reply([path]), f"write:{SLUG}": write_reply([path])}
        report = client.post(f"/v1/libraries/{library['id']}/wiki/generate", json={}).json()

        assert report["status"] == "completed", report
        assert report["published"] is True
        library_open = client.app.state.libraries.get(library["id"])
        article = library_open.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")
        assert "## Sources" in article and path in article


def test_an_imported_source_is_usable_when_asking(tmp_path, monkeypatch, web):
    from test_ask import LEAVE as ASK_LEAVE
    from test_ask import ScriptedModel as AskModel
    from test_ask import answer_json, article, wiki_hit, write_article
    from test_files_search import SearchQmd

    monkeypatch.delenv("LORE_LIBRARY_ASK_ARTICLES", raising=False)
    monkeypatch.delenv("LORE_LIBRARY_ASK_EVIDENCE_CHARS", raising=False)
    base, routes = web
    serve(routes, "/leave.md", ASK_LEAVE.encode("utf-8"))
    fake = SearchQmd()
    model = AskModel()
    with service(monkeypatch, tmp_path, qmd=fake, model=model) as client:
        library = made(client, "attendance")
        imported = import_url(client, library["id"], f"{base}/leave.md")
        assert imported.status_code == 201, imported.text
        path = imported.json()["path"]
        library_open = client.app.state.libraries.get(library["id"])
        write_article(library_open, article([path]))
        wiki_hit(library_open, fake)
        model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]

        response = client.post(f"/v1/libraries/{library['id']}/ask", json={"question": "年假有几天？"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["grounding_status"] == "grounded"
        assert [ref["path"] for ref in body["references"]] == [path]
        assert body["references"][0]["text"] == ASK_LEAVE.strip()


# ---- every connection stays pinned to the addresses checked for that hop -----------------------

STUB_CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIBeTCCASCgAwIBAgIUTuFZl1u0946Z2AsHv5ihZG5b20cwCgYIKoZIzj0EAwIw
FjEUMBIGA1UEAwwLdGxzLmV4YW1wbGUwIBcNMjYxMjI1MDkzNzEyWhgPMjEyNjEy
MDEwOTM3MTJaMBYxFDASBgNVBAMMC3Rscy5leGFtcGxlMFkwEwYHKoZIzj0CAQYI
KoZIzj0DAQcDQgAEOUbSdOrj/oR3QldKDixkoNL/g1VY4LNHcGfZhDkwEEqv4/hI
cjcNqQH/cFiGsuQZN+qL2FTpyoZruriMmqSvgqNKMEgwHQYDVR0OBBYEFAqhi79H
1d2VqRU9+e6rfLy3VvTCMA8GA1UdEwEB/wQFMAMBAf8wFgYDVR0RBA8wDYILdGxz
LmV4YW1wbGUwCgYIKoZIzj0EAwIDRwAwRAIgAr/2Gbr4t/DHWQaX5HsnR2RcmbE7
2ivkNvYy71T+30sCIG0jjxMmpdJphAbi0I0hgONciOrqNWvsy1h9GEo1nOUH
-----END CERTIFICATE-----
"""
STUB_PRIVATE_KEY = """-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgb2kQGLKkasf6KJaO
8SKxqTJqPtlEUW5Z5BVtTmT28PuhRANCAAQ5RtJ06uP+hHdCV0oOLGSg0v+DVVjg
s0dwZ9mEOTAQSq/j+EhyNw2pAf9wWIay5Bk36ovYVOnKhmu6uIyapK+C
-----END PRIVATE KEY-----
"""


class _RecordingHandler(_Handler):
    def answer(self):
        self.server.hits.append(self.path)
        return super().answer()


class _RecordingServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _RecordingHandler)
        self.routes = {}
        self.hits = []


class _IPv6RecordingServer(ThreadingHTTPServer):
    daemon_threads = True
    address_family = socket.AF_INET6

    def __init__(self):
        super().__init__(("::1", 0), _RecordingHandler)
        self.routes = {}
        self.hits = []


class _TLSServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, certfile, keyfile):
        super().__init__(("127.0.0.1", 0), _RecordingHandler)
        self.routes = {}
        self.hits = []
        self.sni = []
        self.ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ssl_context.load_cert_chain(certfile, keyfile)

        def record_sni(_ssl_object, server_name, _context):
            self.sni.append(server_name)

        self.ssl_context.set_servername_callback(record_sni)

    def get_request(self):
        sock, address = super().get_request()
        try:
            sock.settimeout(5)
            return self.ssl_context.wrap_socket(sock, server_side=True), address
        except (OSError, ssl.SSLError):
            sock.close()
            raise


@contextmanager
def _recorded_server(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        host = "[::1]" if isinstance(server, _IPv6RecordingServer) else "127.0.0.1"
        scheme = "https" if isinstance(server, _TLSServer) else "http"
        yield f"{scheme}://{host}:{port}", server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def recording_web(monkeypatch):
    monkeypatch.setattr(source_url, "address_blocked", lambda address: False)
    with _recorded_server(_RecordingServer()) as (base, server):
        yield base, server


@contextmanager
def _tls_stub(tmp_path):
    certfile = tmp_path / "stub-cert.pem"
    keyfile = tmp_path / "stub-key.pem"
    certfile.write_text(STUB_CERTIFICATE, encoding="ascii")
    keyfile.write_text(STUB_PRIVATE_KEY, encoding="ascii")
    with _recorded_server(_TLSServer(str(certfile), str(keyfile))) as pair:
        yield pair


def fake_dns(monkeypatch, answers):
    """Resolve each name to its addresses in order, repeating the last one; return every lookup."""
    real = socket.getaddrinfo
    pending = {name: list(addresses) for name, addresses in answers.items()}
    calls = []

    def lookup(host, port, *args, **kwargs):
        if host not in pending:
            return real(host, port, *args, **kwargs)
        addresses = pending[host]
        address = addresses.pop(0) if len(addresses) > 1 else addresses[0]
        calls.append((host, port, address))
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
        return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return calls


def recording_connects(monkeypatch):
    real_socket = socket.socket
    connected = []

    class RecordingSocket(real_socket):
        def connect(self, address):
            connected.append(address)
            return super().connect(address)

    monkeypatch.setattr(socket, "socket", RecordingSocket)
    return connected


def assert_nothing_written(client, library, before):
    library_open = client.app.state.libraries.get(library["id"])
    assert library_open.revision() == before
    assert client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []
    assert git("status", "--porcelain", cwd=where(client, library)) == ""


def test_a_host_rebinding_after_the_check_never_reaches_the_stub(files_client, recording_web, monkeypatch):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/doc.md", LEAVE.encode("utf-8"))
    # The first answer is an approved address with nothing listening; the second is the loopback
    # stub a second lookup would land on. Both are loopback, so nothing leaves the machine.
    lookups = fake_dns(monkeypatch, {"rebind.example": ["::1", "127.0.0.1"]})
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://rebind.example:{port}/doc.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "::1" in answered["detail"]
    assert [address for _host, _port, address in lookups] == ["::1"]
    assert server.hits == []
    assert_nothing_written(files_client, library, before)


def test_a_redirect_to_another_rebinding_host_never_reaches_the_second_hop(
    files_client, recording_web, monkeypatch
):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/start.md", b"", status=302, location=f"http://second.example:{port}/target.md")
    serve(server.routes, "/target.md", LEAVE.encode("utf-8"))
    lookups = fake_dns(monkeypatch, {"second.example": ["::1", "127.0.0.1"]})
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"{base}/start.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "::1" in answered["detail"]
    assert [address for _host, _port, address in lookups] == ["::1"]
    assert server.hits == ["/start.md"]
    assert_nothing_written(files_client, library, before)


def test_multiple_approved_addresses_try_the_next_when_the_first_refuses(
    files_client, recording_web, monkeypatch
):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/multi.md", LEAVE.encode("utf-8"))
    checked = [ipaddress.ip_address("::1"), ipaddress.ip_address("127.0.0.1")]
    resolutions = []

    def resolve(host, resolve_port):
        resolutions.append((host, resolve_port))
        return checked

    monkeypatch.setattr(source_url, "resolved_addresses", resolve)
    connected = recording_connects(monkeypatch)
    library = made(files_client)
    url = f"http://multi.example:{port}/multi.md"

    response = import_url(files_client, library["id"], url)

    assert response.status_code == 201, response.text
    assert server.hits == ["/multi.md"]
    assert resolutions == [("multi.example", port)]
    assert [(address[0], address[1]) for address in connected] == [
        ("::1", port),
        ("127.0.0.1", port),
    ]


def test_when_no_approved_address_connects_the_import_is_refused_with_no_residue(
    files_client, recording_web, monkeypatch
):
    base, server = recording_web
    port = urlsplit(base).port
    checked = [ipaddress.ip_address("::1"), ipaddress.ip_address("127.0.0.2")]
    monkeypatch.setattr(source_url, "resolved_addresses", lambda host, resolve_port: checked)
    connected = recording_connects(monkeypatch)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://dead.example:{port}/dead.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "::1" in answered["detail"] and "127.0.0.2" in answered["detail"]
    assert server.hits == []
    assert [address[0] for address in connected] == ["::1", "127.0.0.2"]
    assert_nothing_written(files_client, library, before)


def test_an_empty_address_resolution_is_refused_before_connecting(files_client, recording_web, monkeypatch):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/empty.md", LEAVE.encode("utf-8"))
    monkeypatch.setattr(source_url, "resolved_addresses", lambda host, resolve_port: [])
    connected = recording_connects(monkeypatch)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://empty.example:{port}/empty.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 422, "invalid-input")
    assert BLOCKED_URL in answered["detail"] and url in answered["detail"]
    assert server.hits == []
    assert connected == []
    assert_nothing_written(files_client, library, before)


def test_a_url_with_a_direct_ipv4_address_is_fetched_like_before(files_client, recording_web):
    base, server = recording_web
    serve(server.routes, "/ip.md", LEAVE.encode("utf-8"))
    library = made(files_client)

    response = import_url(files_client, library["id"], f"{base}/ip.md")

    assert response.status_code == 201, response.text
    assert server.hits == ["/ip.md"]


def test_a_url_with_a_direct_ipv6_address_is_fetched_like_before(files_client, monkeypatch):
    monkeypatch.setattr(source_url, "address_blocked", lambda address: False)
    with _recorded_server(_IPv6RecordingServer()) as (base, server):
        serve(server.routes, "/ip6.md", LEAVE.encode("utf-8"))
        library = made(files_client)

        response = import_url(files_client, library["id"], f"{base}/ip6.md")

        assert response.status_code == 201, response.text
        assert server.hits == ["/ip6.md"]


def test_https_keeps_certificate_checks_and_uses_the_url_hostname_as_sni(files_client, monkeypatch, tmp_path):
    monkeypatch.setattr(source_url, "address_blocked", lambda address: False)
    monkeypatch.setattr(
        source_url,
        "resolved_addresses",
        lambda host, port: [ipaddress.ip_address("127.0.0.1")],
    )
    with _tls_stub(tmp_path) as (base, server):
        serve(server.routes, "/secure.md", LEAVE.encode("utf-8"))
        port = urlsplit(base).port
        library = made(files_client)
        before = files_client.app.state.libraries.get(library["id"]).revision()
        url = f"https://tls.example:{port}/secure.md"

        response = import_url(files_client, library["id"], url)

        answered = problem(response, 502, "source-unreachable")
        assert url in answered["detail"]
        assert "certificate" in answered["detail"].lower()
        assert server.sni == ["tls.example"]
        assert server.hits == []
        assert_nothing_written(files_client, library, before)


class _PoolWithoutBackend:
    def __init__(self, *args, **kwargs):
        pass

    def close(self):
        pass


def test_a_missing_connection_backend_extension_refuses_without_contacting_the_host(
    files_client, recording_web, monkeypatch
):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/doc.md", LEAVE.encode("utf-8"))
    monkeypatch.setattr(source_url.httpcore, "ConnectionPool", _PoolWithoutBackend)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://127.0.0.1:{port}/doc.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert server.hits == []
    assert_nothing_written(files_client, library, before)


class _PoolWithOwnBackend(source_url.httpcore.ConnectionPool):
    """A pool subclass that accepts ``_network_backend`` but keeps its own for connections."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._own_backend = source_url.httpcore.SyncBackend()
        self.handled = 0

    def handle_request(self, request):
        self.handled += 1
        raise RuntimeError("ignores _network_backend")


def test_a_connection_pool_subclass_is_refused_without_contacting_the_host(
    files_client, recording_web, monkeypatch
):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/doc.md", LEAVE.encode("utf-8"))
    make_transport = source_url.httpx.HTTPTransport
    pools = []

    def transport_with_subclass_pool(*args, **kwargs):
        transport = make_transport(*args, **kwargs)
        old = transport._pool
        transport._pool = _PoolWithOwnBackend()
        pools.append(transport._pool)
        old.close()
        return transport

    monkeypatch.setattr(source_url.httpx, "HTTPTransport", transport_with_subclass_pool)
    connected = recording_connects(monkeypatch)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://127.0.0.1:{port}/doc.md"

    response = import_url(files_client, library["id"], url)

    answered = problem(response, 502, "source-unreachable")
    assert url in answered["detail"]
    assert "无法固定已检查的连接地址" in answered["detail"]
    assert [pool.handled for pool in pools] == [0]
    assert server.hits == []
    assert connected == []
    assert_nothing_written(files_client, library, before)


# ---- all approved addresses share the remaining connect deadline -------------------------------


def test_pinned_backend_passes_only_the_remaining_deadline_to_each_connect(monkeypatch):
    calls = []

    def timeout_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        calls.append((host, timeout, time.monotonic()))
        raise source_url.httpcore.ConnectTimeout("模拟超时")

    monkeypatch.setattr(source_url.httpcore.SyncBackend, "connect_tcp", timeout_connect)

    deadline = time.monotonic() + 0.25
    backend = source_url._PinnedBackend("slow.example", 80, [ipaddress.ip_address("127.0.0.1")], deadline)
    with pytest.raises(source_url.httpcore.ConnectTimeout):
        backend.connect_tcp("slow.example", 80, timeout=5.0)
    assert len(calls) == 1
    _host, passed, at = calls[0]
    assert 0 < passed < 5.0
    assert passed <= deadline - at + 0.01

    calls.clear()
    deadline = time.monotonic() + 0.25
    backend = source_url._PinnedBackend("slow.example", 80, [ipaddress.ip_address("127.0.0.1")], deadline)
    with pytest.raises(source_url.httpcore.ConnectTimeout):
        backend.connect_tcp("slow.example", 80, timeout=None)
    assert len(calls) == 1
    _host, passed, at = calls[0]
    assert 0.1 < passed <= deadline - at + 0.01

    calls.clear()
    expired = source_url._PinnedBackend(
        "slow.example",
        80,
        [ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("127.0.0.2")],
        time.monotonic() - 1,
    )
    with pytest.raises(source_url.httpcore.ConnectTimeout):
        expired.connect_tcp("slow.example", 80, timeout=5.0)
    assert calls == []


def test_all_address_timeouts_share_the_remaining_fetch_deadline(files_client, recording_web, monkeypatch):
    base, server = recording_web
    port = urlsplit(base).port
    monkeypatch.setattr(source_url, "FETCH_DEADLINE", 0.4)
    checked = [
        ipaddress.ip_address(address) for address in ("127.0.0.1", "127.0.0.2", "127.0.0.3", "127.0.0.4")
    ]
    monkeypatch.setattr(source_url, "resolved_addresses", lambda host, resolve_port: checked)
    calls = []

    def timeout_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        calls.append((host, time.monotonic(), timeout))
        time.sleep(timeout or 0)
        raise source_url.httpcore.ConnectTimeout("模拟超时")

    monkeypatch.setattr(source_url.httpcore.SyncBackend, "connect_tcp", timeout_connect)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://slow.example:{port}/slow.md"

    started = time.monotonic()
    response = import_url(files_client, library["id"], url)
    elapsed = time.monotonic() - started

    body = problem(response, 504, "source-fetch-timeout")
    assert url in body["detail"] and "超时" in body["detail"]
    assert elapsed < 0.4 + 0.3
    assert 1 <= len(calls) <= len(checked)
    for _host, at, timeout in calls:
        assert timeout is not None and 0 < timeout <= 0.4 + 0.01
        assert at - started + timeout <= 0.4 + 0.3
    assert server.hits == []
    assert_nothing_written(files_client, library, before)


def test_mixed_timeout_and_refusal_is_still_unreachable(files_client, recording_web, monkeypatch):
    base, server = recording_web
    port = urlsplit(base).port
    checked = [ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("127.0.0.2")]
    monkeypatch.setattr(source_url, "resolved_addresses", lambda host, resolve_port: checked)
    calls = []

    def mixed_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        calls.append(host)
        if host == "127.0.0.1":
            raise source_url.httpcore.ConnectTimeout("模拟超时")
        raise source_url.httpcore.ConnectError("连接被拒绝")

    monkeypatch.setattr(source_url.httpcore.SyncBackend, "connect_tcp", mixed_connect)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"http://mixed.example:{port}/mixed.md"

    response = import_url(files_client, library["id"], url)

    body = problem(response, 502, "source-unreachable")
    assert url in body["detail"]
    assert "127.0.0.1" in body["detail"] and "127.0.0.2" in body["detail"]
    assert calls == ["127.0.0.1", "127.0.0.2"]
    assert server.hits == []
    assert_nothing_written(files_client, library, before)


def test_redirect_hops_share_the_remaining_fetch_deadline(files_client, recording_web, monkeypatch):
    base, server = recording_web
    port = urlsplit(base).port
    serve(server.routes, "/go", b"", status=302, location=f"http://second.example:{port}/target.md")
    serve(server.routes, "/target.md", LEAVE.encode("utf-8"))
    monkeypatch.setattr(source_url, "FETCH_DEADLINE", 0.4)
    real_resolve = source_url.resolved_addresses

    def resolve(host, resolve_port):
        if host == "second.example":
            return [ipaddress.ip_address("127.0.0.2"), ipaddress.ip_address("127.0.0.3")]
        return real_resolve(host, resolve_port)

    monkeypatch.setattr(source_url, "resolved_addresses", resolve)
    real_connect = source_url.httpcore.SyncBackend.connect_tcp
    calls = []

    def timeout_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host == "127.0.0.1":
            return real_connect(self, host, port, timeout=timeout, local_address=local_address)
        calls.append((host, timeout))
        time.sleep(timeout or 0)
        raise source_url.httpcore.ConnectTimeout("模拟超时")

    monkeypatch.setattr(source_url.httpcore.SyncBackend, "connect_tcp", timeout_connect)
    library = made(files_client)
    before = files_client.app.state.libraries.get(library["id"]).revision()
    url = f"{base}/go"

    started = time.monotonic()
    response = import_url(files_client, library["id"], url)
    elapsed = time.monotonic() - started

    body = problem(response, 504, "source-fetch-timeout")
    assert url in body["detail"] and "超时" in body["detail"]
    assert elapsed < 0.4 + 0.3
    assert server.hits == ["/go"]
    assert calls and all(host in ("127.0.0.2", "127.0.0.3") for host, _timeout in calls)
    assert all(timeout is not None and 0 < timeout <= 0.4 + 0.01 for _host, timeout in calls)
    assert_nothing_written(files_client, library, before)
