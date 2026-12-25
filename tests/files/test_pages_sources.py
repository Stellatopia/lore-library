"""The sources list page, the download of a PDF original and the directory select of the upload
form (Issue 203).

No database, no model and no browser: the PDF is generated as ``tests/test_pdf_extract.py``
generates one, hand-written raw files are committed with ``sync``.
"""

import asyncio
import hashlib
import re
import tempfile

import pytest
from library_tools import git
from starlette.datastructures import UploadFile
from test_pages import hrefs, query_of, raw_file, write
from test_pages_actions import LEAVE, make_client, post
from test_pdf_extract import HELVETICA, pdf, text

from lore_library.config import LEAST_UPLOAD_BYTES
from lore_library.page import views
from lore_library.sources import MAX_BYTES


@pytest.fixture
def env(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        yield client, library_id, library


def upload_file(client, library_id, filename, data, media, **fields):
    return post(
        client,
        f"/page/libraries/{library_id}/sources",
        files={"file": (filename, data, media)},
        data=fields or None,
        follow_redirects=False,
    )


def path_of(response):
    """The library path the 303 of an upload points at."""
    return query_of(response.headers["location"])["path"]


def rows_of(page):
    return re.findall(r"<tr\b.*?</tr>", page, re.S)


def seed_three_sources(client, library_id, library):
    """A markdown upload, a PDF upload and a hand-written expired source."""
    pdf_data = pdf(text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"])))
    md = upload_file(client, library_id, "leave.md", LEAVE.encode("utf-8"), "text/markdown")
    assert md.status_code == 303, md.text
    report = upload_file(client, library_id, "report.pdf", pdf_data, "application/pdf")
    assert report.status_code == 303, report.text
    write(
        library.path,
        "raw/notes/2026-12-19-old.md",
        raw_file("旧考勤", "2026-12-19", ["旧的规定。"], {"lore_status": "expired"}),
    )
    library.sync()
    return path_of(md), path_of(report), pdf_data


def test_the_sources_page_lists_every_readable_source(env):
    client, library_id, library = env
    md_path, pdf_path, _ = seed_three_sources(client, library_id, library)
    page = client.get(f"/page/libraries/{library_id}/sources")
    assert page.status_code == 200, page.text
    body = page.text

    linked = {query_of(href)["path"] for href in hrefs(body) if "path" in query_of(href)}
    assert {md_path, pdf_path, "raw/notes/2026-12-19-old.md"} <= linked
    assert "过期" in body
    assert "report.pdf" in body and "leave.md" in body

    originals = [href for href in hrefs(body) if href.endswith("/original")]
    assert len(originals) == 1
    pdf_row = next(row for row in rows_of(body) if "/original" in row)
    assert "report.pdf" in pdf_row and "papers" in pdf_row
    for row in rows_of(body):
        if "/original" in row:
            continue
        assert "/original" not in row


def test_an_unreadable_source_is_left_out_and_warned(env):
    client, library_id, library = env
    seed_three_sources(client, library_id, library)
    broken = "raw/notes/2026-12-18-broken.md"
    write(library.path, broken, "---\ntitle: [unclosed\n---\n\n坏了的文件头。\n")
    library.sync()
    body = client.get(f"/page/libraries/{library_id}/sources").text
    assert broken not in {query_of(href)["path"] for href in hrefs(body) if "path" in query_of(href)}
    assert broken in body
    assert "warnings" in body
    assert "没列进来" in body


def test_a_mistyped_status_is_left_out_and_warned(env):
    client, library_id, library = env
    seed_three_sources(client, library_id, library)
    mistyped = "raw/notes/2026-12-17-mistyped.md"
    write(
        library.path,
        mistyped,
        raw_file("写坏的状态", "2026-12-17", ["状态不是三个值之一。"], {"lore_status": "archived"}),
    )
    library.sync()
    body = client.get(f"/page/libraries/{library_id}/sources").text
    assert mistyped not in {query_of(href)["path"] for href in hrefs(body) if "path" in query_of(href)}
    assert mistyped in body


def test_the_list_escapes_the_title(env):
    client, library_id, library = env
    write(
        library.path,
        "raw/articles/2026-12-20-evil.md",
        raw_file("<img src=x onerror=alert(1)>", "2026-12-20", ["正文。"]),
    )
    library.sync()
    body = client.get(f"/page/libraries/{library_id}/sources").text
    assert "<img" not in body
    assert "&lt;img src=x onerror=alert(1)&gt;" in body


def test_the_pdf_original_is_downloaded_and_others_are_refused(env):
    client, library_id, _ = env
    md_path, _, pdf_data = seed_three_sources(client, library_id, env[2])
    pdf_id = hashlib.sha256(pdf_data).hexdigest()
    md_id = next(
        item["id"]
        for item in client.get(f"/v1/libraries/{library_id}/sources").json()["items"]
        if item["path"] == md_path
    )

    original = client.get(f"/page/libraries/{library_id}/sources/{pdf_id}/original")
    assert original.status_code == 200, original.text
    assert original.headers["content-type"] == "application/pdf"
    assert original.headers["content-disposition"].startswith("attachment;")
    assert original.headers["content-disposition"] == f'attachment; filename="{pdf_id}.pdf"'
    assert original.content == pdf_data

    text_one = client.get(f"/page/libraries/{library_id}/sources/{md_id}/original")
    assert text_one.status_code == 422
    assert "invalid-input" in text_one.text

    missing = client.get(f"/page/libraries/{library_id}/sources/{'ab' * 32}/original")
    assert missing.status_code == 404
    assert "source-not-found" in missing.text


def test_the_library_page_links_the_sources_and_offers_the_type(env):
    client, library_id, _ = env
    body = client.get(f"/page/libraries/{library_id}").text
    assert f'href="/page/libraries/{library_id}/sources"' in body
    match = re.search(r'<select name="type">(.*?)</select>', body, re.S)
    assert match, body
    options = re.findall(r'<option value="([^"]*)">', match[1])
    assert options == ["", "articles", "papers", "repos", "notes", "data"]
    assert "按扩展名自动" in match[1]


def test_the_upload_takes_the_directory_from_the_form(env):
    client, library_id, _ = env
    notes = upload_file(client, library_id, "leave.md", LEAVE.encode("utf-8"), "text/markdown", type="notes")
    assert notes.status_code == 303, notes.text
    assert path_of(notes).startswith("raw/notes/")

    auto = upload_file(client, library_id, "second.md", "另一份内容不同的文件。\n".encode(), "text/markdown")
    assert auto.status_code == 303, auto.text
    assert path_of(auto).startswith("raw/articles/")

    papers = upload_file(
        client, library_id, "leave.md", LEAVE.encode("utf-8"), "text/markdown", type="papers"
    )
    assert papers.status_code == 422
    assert "invalid-input" in papers.text

    pdf_data = pdf(text((72, HELVETICA, ["Annual Report"])))
    articles = upload_file(client, library_id, "report.pdf", pdf_data, "application/pdf", type="articles")
    assert articles.status_code == 422
    assert "invalid-input" in articles.text

    bogus = upload_file(client, library_id, "leave.md", LEAVE.encode("utf-8"), "text/markdown", type="bogus")
    assert bogus.status_code == 422
    assert "invalid-input" in bogus.text


def test_an_empty_library_says_so(env):
    client, library_id, _ = env
    body = client.get(f"/page/libraries/{library_id}/sources").text
    assert "还没有来源" in body
    assert f'href="/page/libraries/{library_id}"' in body


def test_an_empty_upload_submission_is_refused_without_writing(env):
    client, library_id, library = env
    before = library.revision()
    response = post(client, f"/page/libraries/{library_id}/sources", files={"type": (None, "notes")})
    assert response.status_code == 422, response.text
    assert "invalid-input" in response.text
    assert library.revision() == before
    assert client.get(f"/v1/libraries/{library_id}/sources").json()["items"] == []


# ---- the upload limit on both entries ---------------------------------------------------------


def pdf_of_size(size):
    """A valid PDF of exactly ``size`` bytes: reportlab's document and a trailing PDF comment."""
    base = pdf(text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"])))
    assert len(base) + 2 <= size
    return base + b"\n%" + b"x" * (size - len(base) - 2)


def source_items(client, library_id):
    return client.get(f"/v1/libraries/{library_id}/sources").json()["items"]


@pytest.mark.parametrize("entry", ["interface", "page"])
@pytest.mark.parametrize("delta, accepted", [(-1, True), (0, True), (1, False)])
def test_the_same_pdf_limit_holds_on_the_interface_and_the_page(
    tmp_path, monkeypatch, entry, delta, accepted
):
    limit = LEAST_UPLOAD_BYTES
    reads = []
    original_read = UploadFile.read

    async def recording_read(self, size=-1):
        chunk = await original_read(self, size)
        reads.append((size, len(chunk)))
        return chunk

    monkeypatch.setattr(UploadFile, "read", recording_read)
    with make_client(tmp_path, monkeypatch, max_upload_bytes=limit) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        before = library.revision()
        data = pdf_of_size(limit + delta)
        if entry == "interface":
            response = client.post(
                f"/v1/libraries/{library_id}/sources",
                params={"filename": "report.pdf"},
                content=data,
                headers={"Content-Type": "application/octet-stream"},
            )
        else:
            response = upload_file(client, library_id, "report.pdf", data, "application/pdf")
        if accepted:
            assert response.status_code in (201, 303), response.text
            assert library.revision() == before + 1
            assert len(source_items(client, library_id)) == 1
        else:
            assert response.status_code == 413, response.text
            assert "source-too-large" in response.text
            assert library.revision() == before
            assert source_items(client, library_id) == []
            digest = hashlib.sha256(data).hexdigest()
            assert not (library.path / "lore" / "originals" / f"{digest}.pdf").exists()
            assert not (library.path / "lore" / "sources" / "papers").exists()
        if entry == "page":
            assert reads and all(size > 0 for size, _ in reads)
            assert sum(got for _, got in reads) <= limit + 1


def test_the_page_upload_stops_reading_once_the_limit_is_passed(tmp_path, monkeypatch):
    limit = LEAST_UPLOAD_BYTES
    data = pdf_of_size(limit + 2 * 1024 * 1024)
    reads = []
    original_read = UploadFile.read

    async def recording_read(self, size=-1):
        chunk = await original_read(self, size)
        reads.append((size, len(chunk)))
        return chunk

    monkeypatch.setattr(UploadFile, "read", recording_read)
    with make_client(tmp_path, monkeypatch, max_upload_bytes=limit) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        before = library.revision()
        response = upload_file(client, library_id, "large.pdf", data, "application/pdf")
        assert response.status_code == 413, response.text
        assert "source-too-large" in response.text
        assert reads and all(size > 0 for size, _ in reads)
        assert sum(got for _, got in reads) == limit + 1  # the rest of the upload stays unread
        assert library.revision() == before and source_items(client, library_id) == []


def test_the_page_refuses_a_text_upload_over_one_mib(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        before = library.revision()
        response = upload_file(client, library_id, "big.md", b"x" * (MAX_BYTES + 1), "text/markdown")
        assert response.status_code == 413, response.text
        assert "source-too-large" in response.text
        assert library.revision() == before and source_items(client, library_id) == []


# ---- a missing status is not shown as current (#217) ------------------------------------------


@pytest.mark.parametrize("status", [None, ""], ids=["missing", "empty"])
def test_a_source_without_a_status_is_not_shown_as_current(status):
    record = {
        "path": "raw/articles/2026-12-20-plain.md",
        "status": status,
        "type": "articles",
        "ingested": "2026-12-20",
        "format": "md",
        "title": "没有状态的来源",
        "filename": "plain.md",
    }
    page = views.sources_page("handbook", [record])
    assert "现行" not in page
    assert "没填" in page


def test_a_source_meta_without_a_status_is_not_shown_as_current():
    meta = views.source_meta({}, None)
    assert "现行" not in meta
    assert "没填" in meta


# ---- chunked uploads without a declared length stop at the limit ----------------------------


async def asgi_post(app, path, query, headers, pieces, pulled):
    """POST to the ASGI app, pulling the body one piece at a time only when the app asks for it:
    no length is declared, and what the app never reads never counts as pulled."""
    raw_headers = [(b"host", b"127.0.0.1")] + [
        (name.lower().encode(), value.encode()) for name, value in headers.items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": raw_headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 80),
        "state": {},
    }
    pieces = iter(pieces)
    status = {"code": None}
    body = []

    async def receive():
        try:
            piece = next(pieces)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}
        pulled["bytes"] += len(piece)
        return {"type": "http.request", "body": piece, "more_body": True}

    async def send(message):
        if message["type"] == "http.response.start":
            status["code"] = message["status"]
        elif message["type"] == "http.response.body":
            body.append(message.get("body", b""))

    await app(scope, receive, send)
    return status["code"], b"".join(body)


@pytest.mark.parametrize("entry", ["interface", "page"])
def test_a_chunked_upload_without_a_length_stops_at_the_limit_and_cleans_staging(
    tmp_path, monkeypatch, entry
):
    limit = LEAST_UPLOAD_BYTES
    chunk_size = 64 * 1024
    data = pdf_of_size(limit + 4 * 1024 * 1024)
    pulled = {"bytes": 0}
    staged = {"bytes": 0}
    temp_root = tmp_path / "spool"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    original_write = tempfile.SpooledTemporaryFile.write

    def recording_write(self, chunk):
        staged["bytes"] += len(chunk)
        return original_write(self, chunk)

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "write", recording_write)
    boundary = "----lore250boundary"
    prefix = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="large.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()
    suffix = f"\r\n--{boundary}--\r\n".encode()
    file_chunks = [data[offset : offset + chunk_size] for offset in range(0, len(data), chunk_size)]
    with make_client(tmp_path, monkeypatch, max_upload_bytes=limit) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        before = library.revision()
        if entry == "interface":
            status, answer = asyncio.run(
                asgi_post(
                    client.app,
                    f"/v1/libraries/{library_id}/sources",
                    "filename=large.pdf",
                    {"content-type": "application/octet-stream"},
                    file_chunks,
                    pulled,
                )
            )
        else:
            status, answer = asyncio.run(
                asgi_post(
                    client.app,
                    f"/page/libraries/{library_id}/sources",
                    "",
                    {
                        "content-type": f"multipart/form-data; boundary={boundary}",
                        "sec-fetch-site": "same-origin",
                    },
                    [prefix, *file_chunks, suffix],
                    pulled,
                )
            )
        assert status == 413, answer
        assert b"source-too-large" in answer
        assert staged["bytes"] <= limit + 1  # no full file was staged first
        assert pulled["bytes"] <= limit + 2 * chunk_size + 4096  # the rest was never pulled
        assert library.revision() == before
        assert source_items(client, library_id) == []
        assert git("status", "--porcelain", cwd=library.path) == ""
        assert not (library.path / "lore" / "originals").exists()
        assert not (library.path / "lore" / "sources").exists()
        assert list(temp_root.iterdir()) == []  # staging was cleaned up
