"""Reading a PDF by pages and with page context (LL-212): ``context_pages`` on
``POST .../sources/resolve`` and ``GET .../sources/{id}/content``, ``page`` on the content read,
and the default ``LORE_LIBRARY_PAGE_CONTEXT_PAGES``.

The PDFs are generated here with reportlab, as ``tests/test_pdf_extract.py`` generates them: five
pages of three lines each, so every page is four lines of body with its ``## Page N`` heading and
``page_starts`` is ``(1, 5, 9, 13, 17)``. Real Git in temporary directories, no database, no model.
"""

import pytest
from test_pdf_extract import HELVETICA, pdf, text

from files.files_tools import files_client, service  # noqa: F401 - the fixture, imported for pytest
from lore_library.files_api import StartupRefused

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
CONTENT = SOURCES + "/{source_id}/content"
RESOLVE = SOURCES + "/resolve"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
THREE_LINES = text((72, HELVETICA, ["one", "two", "three"]))
FIVE_PAGES = pdf(*[THREE_LINES for _ in range(5)])
STARTS = (1, 5, 9, 13, 17)  # the first line of every page: four lines of body to a page
LAST_LINE = 20


def made(client, name="papers"):
    response = client.post(COLLECTION, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def ingested(client, library_id, filename, data):
    response = client.post(
        SOURCES.format(library_id=library_id),
        params={"filename": filename},
        content=data,
        headers=OCTET_STREAM,
    )
    assert response.status_code == 201, response.text
    return response.json()


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def by_the_contract(client, body, schema):
    import jsonschema

    served = client.get("/openapi.json").json()
    ref = {"$ref": f"#/components/schemas/{schema}", "components": served["components"]}
    jsonschema.validate(body, ref)


def asked(client, library, source_id, start, end, **fields):
    """One resolve, the answer whatever status it is: the page tests ask for 422s too."""
    body = {"source_ref": {"source_id": source_id, "start_line": start, "end_line": end}}
    taken = ("context_lines", "context_pages", "quote")
    body.update({key: value for key, value in fields.items() if key in taken})
    return client.post(RESOLVE.format(library_id=library["id"]), json=body)


def resolved(client, library, source_id, start, end, **fields):
    response = asked(client, library, source_id, start, end, **fields)
    assert response.status_code == 200, response.text
    return response.json()


def content(client, library, source_id, **parameters):
    return client.get(CONTENT.format(library_id=library["id"], source_id=source_id), params=parameters)


# ---- the resolve of a PDF source carries the pages around ---------------------------------------


def test_a_resolve_of_a_pdf_carries_the_pages_around_by_default(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    answer = resolved(files_client, library, source["id"], 6, 6)
    by_the_contract(files_client, answer, "ResolveResult")
    assert answer["context_pages"] == {"page": 2, "from": 1, "to": 3}
    assert answer["context_start_line"] == 1 and answer["context_end_line"] == 12
    lines = answer["context"].split("\n")
    assert len(lines) == 12
    assert lines[0] == "## Page 1" and lines[4] == "## Page 2"
    assert answer["text"] == "one"  # the first of the three lines of the second page
    assert [line["line"] for line in answer["lines"]] == [6]


def test_a_resolve_with_context_pages_of_zero_carries_no_context(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    answer = resolved(files_client, library, source["id"], 6, 6, context_pages=0)
    by_the_contract(files_client, answer, "ResolveResult")
    for field in ("context", "context_start_line", "context_end_line", "context_pages"):
        assert field not in answer


def test_a_resolve_with_context_pages_of_five_reaches_the_last_page(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    answer = resolved(files_client, library, source["id"], 6, 6, context_pages=5)
    assert answer["context_pages"] == {"page": 2, "from": 1, "to": 5}
    assert answer["context_start_line"] == 1 and answer["context_end_line"] == LAST_LINE


def test_a_resolve_with_context_lines_still_answers_lines_only(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    answer = resolved(files_client, library, source["id"], 6, 6, context_lines=2)
    by_the_contract(files_client, answer, "ResolveResult")
    assert answer["context_start_line"] == 4 and answer["context_end_line"] == 8
    assert "context_pages" not in answer


def test_a_resolve_that_names_both_contexts_at_once_is_422(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = asked(files_client, library, source["id"], 6, 6, context_lines=2, context_pages=1)
    problem(response, 422, "invalid-input")
    answer = resolved(files_client, library, source["id"], 6, 6, context_lines=2, context_pages=0)
    assert answer["context_start_line"] == 4  # a context_pages of 0 asks for the lines around


@pytest.mark.parametrize("given", [6, -1, "2", True], ids=["too-many", "negative", "text", "boolean"])
def test_a_context_pages_that_is_not_one_whole_number_from_0_to_5_is_422(files_client, given):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = asked(files_client, library, source["id"], 6, 6, context_pages=given)
    problem(response, 422, "invalid-input")


@pytest.mark.parametrize(
    "given",
    ["abc", "-1", "99999999999999999999", "9" * 5000],
    ids=["text", "negative", "huge", "too-many-digits"],
)
def test_a_content_context_pages_that_is_not_0_to_5_is_422(files_client, given):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], start_line=6, end_line=7, context_pages=given)
    problem(response, 422, "invalid-input")


def test_a_source_without_pages_ignores_the_context_pages(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", b"first line\nsecond line\n")
    answer = resolved(files_client, library, source["id"], 1, 1, context_pages=3)
    by_the_contract(files_client, answer, "ResolveResult")
    for field in ("context", "context_start_line", "context_end_line", "context_pages"):
        assert field not in answer


# ---- the content read of a PDF by page ----------------------------------------------------------


def test_the_content_read_of_a_pdf_carries_the_pages_around(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], start_line=6, end_line=7)
    assert response.status_code == 200, response.text
    said = response.json()
    by_the_contract(files_client, said, "SourceLines")
    assert [line["line"] for line in said["lines"]] == [6, 7]
    assert said["context_pages"] == {"page": 2, "from": 1, "to": 3}
    assert said["context_start_line"] == 1 and said["context_end_line"] == 12
    assert len(said["context"].split("\n")) == 12


def test_the_content_read_of_one_page_answers_the_lines_of_that_page(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], page=2)
    assert response.status_code == 200, response.text
    said = response.json()
    by_the_contract(files_client, said, "SourceLines")
    assert said["start_line"] == 5 and said["end_line"] == 8
    assert [line["text"] for line in said["lines"]] == ["## Page 2", "one", "two", "three"]
    assert [line["page"] for line in said["lines"]] == [2, 2, 2, 2]
    assert "context" not in said and "context_pages" not in said


def test_a_page_alone_reads_that_page(files_client):
    """A ``page`` of 1 with no other parameter is a read of the first page, not of the bytes: the
    architect settled it under the PR (LL-212)."""
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], page=1)
    assert response.status_code == 200, response.text
    said = response.json()
    by_the_contract(files_client, said, "SourceLines")
    assert said["start_line"] == 1 and said["end_line"] == 4
    assert [line["text"] for line in said["lines"]] == ["## Page 1", "one", "two", "three"]
    assert [line["page"] for line in said["lines"]] == [1, 1, 1, 1]
    assert "context" not in said and "context_pages" not in said


def test_a_page_read_with_context_pages_answers_the_pages_around(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], page=2, context_pages=1)
    assert response.status_code == 200, response.text
    said = response.json()
    by_the_contract(files_client, said, "SourceLines")
    assert said["start_line"] == 1 and said["end_line"] == 12
    assert said["context_pages"] == {"page": 2, "from": 1, "to": 3}
    assert "context" not in said
    assert [line["line"] for line in said["lines"]] == list(range(1, 13))


@pytest.mark.parametrize(
    "parameters",
    [
        {"page": 6},
        {"page": 0},
        {"page": 2, "start_line": 5},
        {"page": "x"},
        {"start_line": 6, "end_line": 7, "context_pages": "x"},
    ],
    ids=["beyond", "zero", "with-a-range", "not-a-number", "context-pages-not-a-number"],
)
def test_a_page_the_source_does_not_have_is_422(files_client, parameters):
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], **parameters)
    problem(response, 422, "invalid-input")


def test_context_pages_without_a_range_is_422(files_client):
    """Reading the bytes of the original takes no context: ``context_pages`` without ``page`` or a
    line range is refused. A ``page`` alone is a page read, not a read of the bytes, as the
    architect settled under the PR (LL-212)."""
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    problem(content(files_client, library, source["id"], context_pages=1), 422, "invalid-input")


def test_a_source_without_pages_refuses_a_page_but_ignores_the_context(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", b"first line\nsecond line\n")
    plain = content(files_client, library, source["id"], start_line=1, end_line=1)
    with_context = content(files_client, library, source["id"], start_line=1, end_line=1, context_pages=3)
    assert with_context.status_code == 200 and with_context.json() == plain.json()
    problem(content(files_client, library, source["id"], page=1), 422, "invalid-input")


def test_the_limit_of_400_lines_is_one_of_the_range_only(monkeypatch, files_client):
    from lore_library import files_api

    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    monkeypatch.setattr(files_api, "LINE_MOST", 2)
    response = content(files_client, library, source["id"], page=2)
    assert response.status_code == 200, response.text
    assert len(response.json()["lines"]) == 4  # a whole page, whatever LINE_MOST says
    problem(content(files_client, library, source["id"], start_line=5, end_line=8), 422, "invalid-input")


# ---- the default comes from the setting ---------------------------------------------------------


def test_the_default_of_the_setting_is_what_a_resolve_without_parameters_takes(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path, page_context_pages=3) as client:
        library = made(client, name="wide")
        source = ingested(client, library["id"], "annual-report.pdf", FIVE_PAGES)
        answer = resolved(client, library, source["id"], 6, 6)
        assert answer["context_pages"] == {"page": 2, "from": 1, "to": 5}  # seven pages asked, five there are
    with service(monkeypatch, tmp_path, page_context_pages=0) as client:
        library = made(client, name="narrow")
        source = ingested(client, library["id"], "annual-report.pdf", FIVE_PAGES)
        answer = resolved(client, library, source["id"], 6, 6)
        for field in ("context", "context_start_line", "context_end_line", "context_pages"):
            assert field not in answer


@pytest.mark.parametrize("given", ["6", "-1", "two"], ids=["too-many", "negative", "not-a-number"])
def test_a_default_that_is_not_one_whole_number_from_0_to_5_refuses_the_start(monkeypatch, tmp_path, given):
    monkeypatch.setenv("LORE_LIBRARY_PAGE_CONTEXT_PAGES", given)
    with pytest.raises(StartupRefused, match="LORE_LIBRARY_PAGE_CONTEXT_PAGES"):
        with service(monkeypatch, tmp_path):
            pass


@pytest.mark.parametrize("written", ["[2]", "two"], ids=["list", "not-a-number"])
def test_a_page_count_that_is_not_a_number_is_left_out_and_read_again_once_fixed(files_client, written):
    """A broken page_count of one source is not a 500 and does not hide another source; fixing the
    file is seen without a restart (Issue #251, absorbed #309)."""
    library = made(files_client)
    good = ingested(files_client, library["id"], "good.pdf", FIVE_PAGES)
    bad = ingested(files_client, library["id"], "bad.pdf", pdf(THREE_LINES, THREE_LINES))
    assert (
        files_client.get(SOURCE.format(library_id=library["id"], source_id=good["id"])).json()["page_count"]
        == 5
    )
    path = files_client.app.state.libraries.get(library["id"]).path / bad["path"]
    original = path.read_text(encoding="utf-8")
    assert "page_count: 2" in original
    path.write_text(original.replace("page_count: 2", f"page_count: {written}"), encoding="utf-8")

    detail = files_client.get(SOURCE.format(library_id=library["id"], source_id=bad["id"]))
    assert detail.status_code == 200, detail.text
    assert "page_count" not in detail.json()
    listed = files_client.get(SOURCES.format(library_id=library["id"]))
    assert listed.status_code == 200, listed.text
    counts = {item["id"]: item.get("page_count") for item in listed.json()["items"]}
    assert counts == {bad["id"]: None, good["id"]: 5}

    path.write_text(original, encoding="utf-8")
    fixed = files_client.get(SOURCE.format(library_id=library["id"], source_id=bad["id"]))
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["page_count"] == 2


@pytest.mark.parametrize("given", ["0", "5", None], ids=["zero", "five", "unset"])
def test_a_default_within_the_range_starts_the_service(monkeypatch, tmp_path, given):
    from lore_library.config import DEFAULT_PAGE_CONTEXT_PAGES

    if given is None:
        monkeypatch.delenv("LORE_LIBRARY_PAGE_CONTEXT_PAGES", raising=False)
    else:
        monkeypatch.setenv("LORE_LIBRARY_PAGE_CONTEXT_PAGES", given)
    with service(monkeypatch, tmp_path) as client:
        assert client.app.state.settings.page_context_pages == (
            int(given) if given else DEFAULT_PAGE_CONTEXT_PAGES
        )
