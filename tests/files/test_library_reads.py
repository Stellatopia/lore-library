"""``DiskLibrary.read_bytes`` and ``DiskLibrary.read_source`` called directly (LL-L2d-2): the bytes
and the source of a text upload and of a PDF, and a path that walks out of the library, stands
still or carries an empty segment is refused before anything is opened.

The library is filled through the service, so the files are the ones a real upload lays down; the
two methods are then called on the ``DiskLibrary`` the service holds, not through a route.
"""

import pytest
from library_tools import git
from test_pdf_extract import HELVETICA, pdf, text

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest
from lore_library.library_git import LibraryError
from lore_library.source_view import read_lines

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
FIRST = text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"]))


def made(client, name="notes"):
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


def disk(client, library):
    """The ``DiskLibrary`` the service holds for ``library``."""
    return client.app.state.libraries.get(library["id"])


def refuses(library, path):
    """``path`` is refused by both reads as ``invalid-source-file``."""
    for read in (library.read_bytes, library.read_source):
        with pytest.raises(LibraryError) as raised:
            read(path)
        assert raised.value.reason == "invalid-source-file", path


# ---- the two reads on a text upload ---------------------------------------------------------


def test_read_bytes_returns_the_bytes_of_a_text_upload(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", b"first line\nsecond line\n")
    raw = files_client.app.state.hub.path / library["path"] / source["path"]
    assert disk(files_client, library).read_bytes(source["path"]) == raw.read_bytes()
    assert b"first line\nsecond line\n" in raw.read_bytes()  # the body is kept as it was uploaded


def test_read_source_reads_a_text_upload(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", b"first line\nsecond line\n")
    raw = disk(files_client, library).read_source(source["path"])
    assert raw.path == source["path"]
    assert raw.body == "first line\nsecond line\n"
    assert raw.status == "current"
    assert [line.text for line in read_lines(raw, 1, 2)] == ["first line", "second line"]


# ---- the two reads on a PDF -----------------------------------------------------------------


def test_read_bytes_of_a_pdf_is_its_original(files_client):
    library = made(files_client)
    data = pdf(FIRST)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    reads = disk(files_client, library)
    assert reads.read_bytes(f"lore/originals/{source['id']}.pdf") == data  # the original, byte for byte
    assert reads.read_bytes(source["path"]).startswith(b"---\n")  # the raw file is the front matter, the body


def test_read_source_reads_a_pdf_with_the_page_of_its_lines(files_client):
    library = made(files_client)
    data = pdf(FIRST, FIRST)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    raw = disk(files_client, library).read_source(source["path"])
    assert raw.path == source["path"]
    lines = read_lines(raw, 1, len(raw.body.splitlines()))
    assert lines[0].page == 1
    assert [line.page for line in lines if line.line > 1][-1] == 2  # the second page begins here
    assert git("status", "--porcelain", cwd=files_client.app.state.hub.path / library["path"]) == ""


def test_read_source_of_a_pdf_carries_the_first_line_of_every_page(files_client):
    from lore_library.pdf_extract import extract_pdf

    library = made(files_client)
    data = pdf(FIRST, FIRST)
    source = ingested(files_client, library["id"], "annual-report.pdf", data)
    raw = disk(files_client, library).read_source(source["path"])
    assert raw.page_starts == extract_pdf(data).page_starts  # what the position map recorded


def test_read_source_of_a_text_upload_carries_no_pages(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", b"first line\nsecond line\n")
    assert disk(files_client, library).read_source(source["path"]).page_starts is None


# ---- a path that leaves the library ---------------------------------------------------------


def test_a_path_that_walks_out_of_the_library_is_refused(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", b"first line\nsecond line\n")
    kept = files_client.app.state.hub.path / library["path"] / "outside.md"
    kept.write_bytes(b"secret outside the library\n")  # a walk-out must not come back with this
    outside = disk(files_client, library)
    for path in (
        "raw/../../outside.md",
        "raw/articles/../../outside.md",
        "raw/../outside.md",
        "raw/articles/./x.md",
        "raw/articles//x.md",
        "raw",
        "lore",
    ):
        refuses(outside, path)
    raw = files_client.app.state.hub.path / library["path"] / source["path"]
    assert outside.read_bytes(source["path"]) == raw.read_bytes()  # the good path still reads
    assert kept.read_bytes() == b"secret outside the library\n"  # it is still there, unread
