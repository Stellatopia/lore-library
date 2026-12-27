"""Reading a PDF by pages and with page context (LL-212): ``context_pages`` on
``POST .../sources/resolve`` and ``GET .../sources/{id}/content``, ``page`` on the content read,
and the default ``LORE_LIBRARY_PAGE_CONTEXT_PAGES``.

The PDFs are generated here with reportlab, as ``tests/test_pdf_extract.py`` generates them: five
pages of three lines each, so every page is four lines of body with its ``## Page N`` heading and
``page_starts`` is ``(1, 5, 9, 13, 17)``. Real Git in temporary directories, no database, no model.
"""

import pytest
from test_pdf_extract import HELVETICA, SONG, blank, pdf, text

from files.files_tools import files_client, service  # noqa: F401 - the fixture, imported for pytest
from lore_library.files_api import StartupRefused
from lore_library.pdf_extract import TEXTLESS_PAGE, extract_pdf
from lore_library.source_view import PageMap, make_raw_source, read_lines, reading_ranges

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


@pytest.mark.parametrize(
    ("page", "start_line", "end_line", "texts"),
    [
        (1, 1, 4, ["## Page 1", "one", "two", "three"]),
        (2, 5, 8, ["## Page 2", "one", "two", "three"]),
    ],
    ids=["first-page", "second-page"],
)
def test_a_page_alone_reads_that_page(files_client, page, start_line, end_line, texts):
    """A ``page`` alone is a read of that page, not of the bytes (LL-212)."""
    library = made(files_client)
    source = ingested(files_client, library["id"], "annual-report.pdf", FIVE_PAGES)
    response = content(files_client, library, source["id"], page=page)
    assert response.status_code == 200, response.text
    said = response.json()
    by_the_contract(files_client, said, "SourceLines")
    assert said["start_line"] == start_line and said["end_line"] == end_line
    assert [line["text"] for line in said["lines"]] == texts
    assert [line["page"] for line in said["lines"]] == [page] * 4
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


# ---- reading ranges -------------------------------------------------------------


def test_a_pdf_reads_whole_at_the_limit_then_prefers_pages_and_falls_back_to_lines(files_client):
    library = made(files_client)
    record = ingested(files_client, library["id"], "pages.pdf", FIVE_PAGES)
    source = files_client.app.state.libraries.get(library["id"]).read_source(record["path"])
    assert source.page_starts == STARTS
    assert not source.body.endswith("\n")
    original = read_lines(source, 1, LAST_LINE)
    full = "".join(f"L{line.line}|{line.text}\n" for line in original)
    for budget, starts in [(len(full), [1]), (len(full) - 1, [1, 17]), (47, list(STARTS))]:
        ranges, gaps = reading_ranges(source, budget)
        assert not gaps
        assert [r.start_line for r in ranges] == starts
        assert all(len(r.text) <= budget for r in ranges)
        assert "".join(r.text for r in ranges) == full
        assert [line for r in ranges for line in read_lines(source, r.start_line, r.end_line)] == original

    ranges, gaps = reading_ranges(source, 17)
    assert not gaps
    assert all(len(r.text) <= 17 for r in ranges)
    assert "".join(r.text for r in ranges) == full
    assert [n for r in ranges for n in range(r.start_line, r.end_line + 1)] == list(range(1, 21))


def test_a_textless_page_is_a_gap_and_the_next_page_keeps_its_numbers():
    extracted = extract_pdf(pdf(THREE_LINES, blank, THREE_LINES, blank))
    assert extracted.textless_pages == (2, 4)
    starts = extracted.page_starts
    head = '---\ntitle: Pages\ntextless_pages: ["2", "4"]\n---\n\n'
    source = make_raw_source("pages.md", (head + extracted.text).encode(), PageMap(starts, 12), starts)
    ranges, gaps = reading_ranges(source, 1000)
    assert [(r.start_line, r.end_line) for r in ranges] == [(1, 4), (7, 10)]
    assert [(g.start_line, g.end_line, g.page, g.reason) for g in gaps] == [
        (5, 6, 2, "textless_page"),
        (11, 12, 4, "textless_page"),
    ]
    assert [line.page for line in read_lines(source, 7, 10)] == [3] * 4
    assert ranges[-1].text == "L7|## Page 3\nL8|one\nL9|two\nL10|three\n"
    assert TEXTLESS_PAGE not in "".join(r.text for r in ranges)


def test_a_line_too_long_on_a_mapped_page_is_located_even_without_a_page_callback():
    from lore_library.citations import RawSource

    source = RawSource(
        "pages.md", "## Page 1\n甲\n## Page 2\n" + "乙" * 20 + "\n丙", None, "current", page_starts=(1, 3)
    )
    ranges, gaps = reading_ranges(source, 18)
    assert [r.text for r in ranges] == ["L1|## Page 1\nL2|甲\n", "L3|## Page 2\n", "L5|丙\n"]
    assert [(g.start_line, g.end_line, g.page, g.reason) for g in gaps] == [(4, 4, 2, "line_too_long")]
    ranges, gaps = reading_ranges(source, 1)
    assert not ranges
    assert [(g.start_line, g.page) for g in gaps] == [(1, 1), (2, 1), (3, 2), (4, 2), (5, 2)]


@pytest.mark.parametrize("empty_page", [1, 2, None])
def test_only_a_recorded_textless_page_is_a_gap(files_client, empty_page):
    library = made(files_client)
    literal = text((72, SONG, [TEXTLESS_PAGE]))
    data = pdf(*(blank if page == empty_page else literal for page in (1, 2)))
    expected = [empty_page] if empty_page else []
    assert extract_pdf(data).textless_pages == tuple(expected)
    record = ingested(files_client, library["id"], "pages.pdf", data)
    assert record["textless_pages"] == expected
    source = files_client.app.state.libraries.get(library["id"]).read_source(record["path"])
    assert source.page_starts == (1, 3)
    assert source.body == f"## Page 1\n{TEXTLESS_PAGE}\n## Page 2\n{TEXTLESS_PAGE}"

    ranges, gaps = reading_ranges(source, 1000)
    assert [gap.page for gap in gaps] == expected
    if empty_page is None:
        assert [(r.start_line, r.end_line) for r in ranges] == [(1, 4)]
    else:
        first = 2 * empty_page - 1
        assert [(g.start_line, g.end_line, g.reason) for g in gaps] == [(first, first + 1, "textless_page")]
        readable = (3, 4) if empty_page == 1 else (1, 2)
        assert [(r.start_line, r.end_line) for r in ranges] == [readable]
    assert "".join(r.text for r in ranges) == "".join(
        f"L{line.line}|{line.text}\n" for line in read_lines(source, 1, 4) if line.page != empty_page
    )
