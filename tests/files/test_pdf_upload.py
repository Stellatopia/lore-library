"""Uploading a PDF under the ``files`` storage (LL-L2d-2): the original, the raw file and the
position map of one upload, in one commit; the limit ``LORE_LIBRARY_MAX_UPLOAD_BYTES``.

The PDFs are generated here with reportlab, as ``tests/test_pdf_extract.py`` generates them. Real
Git in temporary directories, no database, no model.
"""

import hashlib
import json

import pytest
from library_tools import git
from test_pdf_extract import HELVETICA, encrypted, pdf, text

from files.files_tools import files_client, service  # noqa: F401 - the fixture, imported for pytest
from lore_library.config import DEFAULT_UPLOAD_BYTES, LEAST_UPLOAD_BYTES, Settings, configured_upload_bytes
from lore_library.files_api import StartupRefused, check_upload
from lore_library.pdf_extract import extract_pdf
from lore_library.problems import Problem
from lore_library.sources import MAX_BYTES

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
CONTENT = SOURCES + "/{source_id}/content"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
FIRST = text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"]))
SECOND = text((72, HELVETICA, ["第二章 摘要"]))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def made(client, name="papers"):
    response = client.post(COLLECTION, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, library_id, filename, data, **parameters):
    return client.post(
        SOURCES.format(library_id=library_id),
        params={"filename": filename, **parameters},
        content=data,
        headers=OCTET_STREAM,
    )


def ingested(client, library_id, filename, data, **parameters):
    response = upload(client, library_id, filename, data, **parameters)
    assert response.status_code == 201, response.text
    return response.json()


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def where(client, library):
    return client.app.state.hub.path / library["path"]


def body_of(raw_path):
    """The body of a raw file, everything after its front matter."""
    return raw_path.read_bytes().split(b"\n---\n\n", 1)[1].decode("utf-8")


def positions_of(client, library, source):
    """The position map file of one uploaded PDF, beside its raw file."""
    name = source["path"].rsplit("/", 1)[-1].removesuffix(".md")
    return where(client, library) / "lore" / "sources" / "papers" / f"{name}.json"


# ---- a position map that cannot be read is invalid-source-file, not 500 (LL-186-5) ---------


def test_a_position_map_that_is_not_json_is_answered_422(files_client):
    library = made(files_client)
    data = pdf(FIRST, SECOND)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    positions_of(files_client, library, source).write_bytes(b"not json\n")
    response = files_client.get(
        CONTENT.format(library_id=library["id"], source_id=source["id"]),
        params={"start_line": 1, "end_line": 1},
    )
    assert response.status_code == 422, response.text
    assert response.json()["type"] == "urn:lorelibrary:problem:invalid-source-file"


# ---- the main path: one upload, three files, one commit -----------------------------------------


def test_a_pdf_upload_lays_three_files_down_in_one_commit(files_client):
    library = made(files_client)
    data = pdf(FIRST, SECOND)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    root = where(files_client, library)
    assert source["format"] == "pdf" and source["type"] == "papers"
    assert source["id"] == source["sha256"] == sha256(data)
    assert source["path"].startswith("raw/papers/")
    assert isinstance(source["page_count"], int) and source["page_count"] == 2
    assert git("status", "--porcelain", cwd=root) == ""
    original = root / "lore/originals" / f"{sha256(data)}.pdf"
    assert original.read_bytes() == data  # the original is the upload, byte for byte
    raw = root / source["path"]
    assert raw.exists()
    assert body_of(raw) == extract_pdf(data).text  # the body is the text that was extracted
    name = source["path"].rsplit("/", 1)[-1].removesuffix(".md")
    positions = json.loads((root / "lore/sources/papers" / f"{name}.json").read_text(encoding="utf-8"))
    assert positions["body_sha256"] == sha256(extract_pdf(data).text.encode("utf-8"))
    assert positions["page_count"] == 2
    assert positions["page_starts"] == list(extract_pdf(data).page_starts)
    assert positions["tool"].startswith("pypdf")
    assert positions["control_chars_replaced"] == 0
    story = git("show", "--name-only", "--format=", "HEAD", cwd=root).splitlines()
    assert f"lore/originals/{sha256(data)}.pdf" in story and source["path"] in story
    assert f"lore/sources/papers/{name}.json" in story  # the three files of one commit
    listed = files_client.get(SOURCES.format(library_id=library["id"])).json()["items"][0]
    assert listed["page_count"] == 2


def test_a_pdf_upload_that_carries_validity_writes_it_in_the_front_matter(files_client):
    library = made(files_client)
    data = pdf(FIRST, SECOND)
    source = ingested(
        files_client,
        library["id"],
        "annual-report.pdf",
        data,
        valid_until="2026-12-31",
        reason="年报，年底换版",
    )
    assert source["valid_until"] == "2026-12-31" and source["reason"] == "年报，年底换版"
    raw = where(files_client, library) / source["path"]
    opening, body = raw.read_bytes().split(b"\n---\n\n", 1)
    head = opening.decode("utf-8")
    assert 'lore_valid_until: "2026-12-31"' in head
    assert 'lore_reason: "年报，年底换版"' in head
    assert "page_count: 2" in head  # the fields only a PDF has are still there
    assert body.decode("utf-8") == extract_pdf(data).text


def test_the_lines_of_a_pdf_carry_their_page(files_client):
    library = made(files_client)
    data = pdf(FIRST, SECOND)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    extracted = extract_pdf(data)
    starts = extracted.page_starts
    assert len(starts) == 2 and starts[0] == 1
    said = files_client.get(
        CONTENT.format(library_id=library["id"], source_id=source["id"]),
        params={"start_line": starts[1], "end_line": starts[1]},
    ).json()
    assert said["lines"][0]["page"] == 2  # the first line of the second page
    assert said["content_sha256"] == sha256(extract_pdf(data).text.encode("utf-8"))
    early = files_client.get(
        CONTENT.format(library_id=library["id"], source_id=source["id"]),
        params={"start_line": 1, "end_line": 1},
    ).json()
    assert early["lines"][0]["page"] == 1


def test_the_bytes_of_a_pdf_are_its_original(files_client):
    library = made(files_client)
    data = pdf(FIRST)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    response = files_client.get(CONTENT.format(library_id=library["id"], source_id=source["id"]))
    assert response.status_code == 200, response.text
    assert response.content == data
    assert response.headers["content-type"].startswith("application/pdf")


def test_an_original_that_was_changed_is_an_integrity_failure(files_client):
    library = made(files_client)
    data = pdf(FIRST, SECOND)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    original = where(files_client, library) / "lore/originals" / f"{sha256(data)}.pdf"
    original.write_bytes(original.read_bytes()[:-1] + b"x")  # one byte of the original, changed
    problem(
        files_client.get(CONTENT.format(library_id=library["id"], source_id=source["id"])),
        500,
        "source-integrity-failure",
    )
    problem(
        files_client.get(
            CONTENT.format(library_id=library["id"], source_id=source["id"]),
            params={"start_line": 1, "end_line": 1},
        ),
        500,
        "source-integrity-failure",
    )


# ---- what is asked of an upload -----------------------------------------------------------------


def test_a_pdf_takes_only_papers_and_a_text_takes_no_papers(files_client):
    library = made(files_client)
    problem(
        upload(files_client, library["id"], "annual.pdf", pdf(FIRST), type="articles"), 422, "invalid-input"
    )
    problem(upload(files_client, library["id"], "rules.md", b"text\n", type="papers"), 422, "invalid-input")
    moved = ingested(files_client, library["id"], "notes.md", b"text\n", type="notes")
    assert moved["path"].startswith("raw/notes/") and moved["type"] == "notes"
    assert "page_count" not in moved  # a text source says no page_count


def test_bytes_that_are_not_what_the_extension_asks_are_refused(files_client):
    library = made(files_client)
    problem(
        upload(files_client, library["id"], "torn.pdf", b"not a pdf at all\n"), 415, "unsupported-media-type"
    )
    problem(upload(files_client, library["id"], "renamed.md", pdf(FIRST)), 422, "invalid-input")
    problem(
        upload(files_client, library["id"], "locked.pdf", encrypted(pdf(FIRST), "")),
        415,
        "unsupported-media-type",
    )
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_the_limit_of_a_pdf_is_the_setting_and_a_text_keeps_one_mib(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path, max_upload_bytes=LEAST_UPLOAD_BYTES) as client:
        library = made(client)
        problem(
            upload(client, library["id"], "big.pdf", pdf(FIRST) + b"x" * LEAST_UPLOAD_BYTES),
            413,
            "source-too-large",
        )
        within = ingested(client, library["id"], "rules.md", b"text\n")
        assert within["format"] == "md"
        problem(upload(client, library["id"], "big.md", b"x" * (1048576 + 1)), 413, "source-too-large")


def test_check_upload_checks_the_bytes_against_the_limit_of_the_extension():
    with pytest.raises(Problem) as over_pdf:
        check_upload("report.pdf", None, b"%PDF-" + b"x" * 6, 10)
    assert over_pdf.value.kind == "source-too-large"
    check_upload("report.pdf", None, b"%PDF-" + b"x" * 5, 10)  # exactly the limit is taken
    with pytest.raises(Problem) as over_text:
        check_upload("rules.md", None, b"x" * (MAX_BYTES + 1), DEFAULT_UPLOAD_BYTES)
    assert over_text.value.kind == "source-too-large"


def test_the_same_bytes_again_are_200_and_write_nothing(files_client):
    library = made(files_client)
    data = pdf(FIRST)
    first = ingested(files_client, library["id"], "annual-report.pdf", data)
    again = upload(files_client, library["id"], "annual-report.pdf", data)
    assert again.status_code == 200 and again.json() == first
    assert files_client.app.state.libraries.get(library["id"]).revision() == 2


# ---- the setting --------------------------------------------------------------------------------


@pytest.mark.parametrize("given", ["no", 1024, 1048575], ids=["not-a-number", "too-small-int", "too-small"])
def test_a_limit_that_is_not_a_number_of_bytes_refuses_the_start(monkeypatch, tmp_path, given):
    with pytest.raises(StartupRefused, match="LORE_LIBRARY_MAX_UPLOAD_BYTES"):
        with service(monkeypatch, tmp_path, max_upload_bytes=given):
            pass


def test_the_default_limit_is_20_mib(monkeypatch):
    monkeypatch.delenv("LORE_LIBRARY_MAX_UPLOAD_BYTES", raising=False)
    assert configured_upload_bytes() == DEFAULT_UPLOAD_BYTES == 20_971_520
    settings = Settings.from_env(
        storage="files", root="/tmp/lore-library-root", runtime_dir="/tmp/lore-library-runtime"
    )
    assert settings.max_upload_bytes == DEFAULT_UPLOAD_BYTES
