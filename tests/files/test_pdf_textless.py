"""A PDF with pages that hold no text (LL-213): only a PDF without a single line of text is
refused; the pages without text keep their page marker and one note line, and the upload answer,
the GET of one source and the list of sources carry ``textless_pages``.

The PDFs are generated with reportlab, as ``tests/test_pdf_extract.py`` generates them. Real Git
in temporary directories, no database, no model.
"""

import json

import jsonschema
import pytest
from library_tools import git
from test_pdf_extract import HELVETICA, SONG, blank, pdf, picture, text
from test_pdf_upload import (
    SOURCES,
    body_of,
    made,
    positions_of,
    problem,
    upload,
    where,
)

from files.files_tools import files_client, service  # noqa: F401 - the fixture, imported for pytest
from lore_library.frontmatter import split
from lore_library.source_view import reading_ranges

FOUR_PAGES = [
    text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"])),
    blank,
    picture(),
    text((72, SONG, ["第二章 摘要"])),
]
NOTE = "（这一页没有可抽取的文字。）"


def by_the_contract(client, body, schema):
    served = client.get("/openapi.json").json()
    jsonschema.validate(body, {"$ref": f"#/components/schemas/{schema}", "components": served["components"]})


def source_of(client, library, filename, data):
    response = upload(client, library["id"], filename, data)
    assert response.status_code == 201, response.text
    return response.json()


def test_a_pdf_with_a_blank_and_a_picture_page_is_taken_and_names_the_textless_pages(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)

    source = source_of(files_client, library, "annual-report.pdf", data)

    assert source["page_count"] == 4
    assert source["textless_pages"] == [2, 3]
    by_the_contract(files_client, source, "Source")
    root = where(files_client, library)
    assert git("status", "--porcelain", cwd=root) == ""


def test_the_raw_file_of_a_pdf_with_textless_pages_says_them_and_carries_the_note(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)
    source = source_of(files_client, library, "annual-report.pdf", data)

    raw = where(files_client, library) / source["path"]
    head = raw.read_bytes().split(b"\n---\n\n", 1)[0].decode("utf-8")
    assert 'textless_pages: ["2", "3"]' in head
    assert body_of(raw) == (
        "## Page 1\nAnnual Report\nFiscal Year 2026\n"
        "## Page 2\n" + NOTE + "\n"
        "## Page 3\n" + NOTE + "\n"
        "## Page 4\n第二章 摘要"
    )
    positions = json.loads(positions_of(files_client, library, source).read_text(encoding="utf-8"))
    assert positions["page_starts"] == [1, 4, 6, 8]


def test_a_get_and_the_list_say_the_textless_pages(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)
    source = source_of(files_client, library, "annual-report.pdf", data)

    got = files_client.get(SOURCES.format(library_id=library["id"]) + f"/{source['id']}").json()
    assert got["textless_pages"] == [2, 3]
    by_the_contract(files_client, got, "Source")
    listed = files_client.get(SOURCES.format(library_id=library["id"])).json()["items"][0]
    assert listed["textless_pages"] == [2, 3]
    by_the_contract(files_client, listed, "Source")


def test_the_lines_of_a_textless_page_carry_its_page(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)
    source = source_of(files_client, library, "annual-report.pdf", data)
    content = "/v1/libraries/{library_id}/sources/{source_id}/content"

    lines = files_client.get(
        content.format(library_id=library["id"], source_id=source["id"]),
        params={"start_line": 4, "end_line": 5},
    ).json()
    assert [line["page"] for line in lines["lines"]] == [2, 2]
    assert lines["lines"][1]["text"] == NOTE


def test_a_resolve_of_the_note_line_carries_its_page(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)
    source = source_of(files_client, library, "annual-report.pdf", data)
    resolve_of = SOURCES.format(library_id=library["id"]) + "/resolve"
    ref = {"source_id": source["id"], "start_line": 5, "end_line": 5}

    answer = files_client.post(resolve_of, json={"source_ref": ref}).json()

    assert answer["status"] == "resolved"
    assert [line["page"] for line in answer["lines"]] == [2]
    assert answer["lines"][0]["text"] == NOTE


def test_a_pdf_where_every_page_has_text_has_an_empty_field(files_client):
    library = made(files_client)
    data = pdf(text((72, HELVETICA, ["Annual Report"])), text((72, SONG, ["第二章"])))
    source = source_of(files_client, library, "annual-report.pdf", data)

    assert source["textless_pages"] == []
    raw = where(files_client, library) / source["path"]
    head = raw.read_bytes().split(b"\n---\n\n", 1)[0].decode("utf-8")
    assert "textless_pages" not in head


def test_a_text_upload_has_no_textless_pages(files_client):
    library = made(files_client)
    response = upload(files_client, library["id"], "notes.md", b"text\n")
    assert response.status_code == 201, response.text

    assert "textless_pages" not in response.json()


def test_a_pdf_uploaded_before_the_field_existed_is_answered_an_empty_list(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)
    source = source_of(files_client, library, "annual-report.pdf", data)
    raw = where(files_client, library) / source["path"]
    head, body = split(raw.read_text(encoding="utf-8"))
    kept = "\n".join(line for line in head.split("\n") if not line.startswith("textless_pages:"))
    raw.write_text("---\n" + kept + "\n---\n\n" + body, encoding="utf-8")
    git("add", ".", cwd=where(files_client, library))
    git("commit", "-m", "drop textless_pages", cwd=where(files_client, library))

    got = files_client.get(
        SOURCES.format(library_id=library["id"]) + f"/{source['id']}",
    ).json()
    assert got["textless_pages"] == []
    original = files_client.app.state.libraries.get(library["id"]).read_source(source["path"])
    ranges, gaps = reading_ranges(original, 1000)
    assert not gaps
    assert [(r.start_line, r.end_line) for r in ranges] == [(1, 9)]
    assert ranges[0].text.count(NOTE) == 2


@pytest.mark.parametrize(
    "bad_line,expected",
    [
        ("textless_pages: 12", []),
        ('textless_pages: ["2", "oops"]', [2]),
    ],
)
def test_a_hand_broken_textless_pages_head_is_skipped(files_client, bad_line, expected):
    library = made(files_client)
    source = source_of(files_client, library, "annual-report.pdf", pdf(*FOUR_PAGES))
    root = where(files_client, library)
    raw = root / source["path"]
    head, body = split(raw.read_text(encoding="utf-8"))
    lines = [bad_line if line.startswith("textless_pages:") else line for line in head.split("\n")]
    raw.write_text("---\n" + "\n".join(lines) + "\n---\n\n" + body, encoding="utf-8")
    git("add", ".", cwd=root)
    git("commit", "-m", "break textless_pages", cwd=root)

    got = files_client.get(SOURCES.format(library_id=library["id"]) + f"/{source['id']}")
    assert got.status_code == 200, got.text
    assert got.json()["textless_pages"] == expected
    listed = files_client.get(SOURCES.format(library_id=library["id"]))
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["textless_pages"] == expected


SCANS = [("scan.pdf", pdf(picture(), picture())), ("empty.pdf", pdf(blank, blank))]


@pytest.mark.parametrize("filename,data", SCANS)
def test_a_pdf_without_a_single_line_of_text_is_still_refused(files_client, filename, data):
    library = made(files_client)
    response = upload(files_client, library["id"], filename, data)

    problem(response, 415, "unsupported-media-type")
    assert "OCR" in response.json()["detail"]
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []
    assert git("status", "--porcelain", cwd=where(files_client, library)) == ""


def test_the_same_bytes_again_are_200_and_say_the_textless_pages(files_client):
    library = made(files_client)
    data = pdf(*FOUR_PAGES)
    first = source_of(files_client, library, "annual-report.pdf", data)

    again = upload(files_client, library["id"], "annual-report.pdf", data)
    assert again.status_code == 200, again.text
    assert again.json() == first
    assert again.json()["textless_pages"] == [2, 3]


def test_the_service_serves_the_merged_contract(files_client):
    served = files_client.get("/openapi.json").json()
    assert "textless_pages" in served["components"]["schemas"]["Source"]["properties"]
