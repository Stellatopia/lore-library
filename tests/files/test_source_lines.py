"""Reading the lines of a source and resolving a reference to them, under the ``files`` storage
(LL-L2d-2): ``GET .../sources/{id}/content`` and ``POST .../sources/resolve``.

The tests ask the service the way a caller does, then look at what the library holds. Real Git in
temporary directories, no database.
"""

import hashlib

import jsonschema
import pytest

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest
from lore_library.citations import RawSource
from lore_library.files_compile import _shown_text
from lore_library.source_view import reading_ranges, show_ranges

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
CONTENT = SOURCE + "/content"
RESOLVE = SOURCES + "/resolve"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
BODY = "全职员工每个工作日工作八小时。\n每周工作五天。\n法定节假日休息。\n"
NOBODY = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
QUOTE = "全职员工每个工作日工作八小时。"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def made(client, name="attendance"):
    response = client.post(COLLECTION, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, library_id, filename, data):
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
    served = client.get("/openapi.json").json()
    jsonschema.validate(body, {"$ref": f"#/components/schemas/{schema}", "components": served["components"]})


def where(client, library):
    return client.app.state.hub.path / library["path"]


def lines_of(client, library, source, start, end):
    response = client.get(
        CONTENT.format(library_id=library["id"], source_id=source["id"]),
        params={"start_line": start, "end_line": end},
    )
    assert response.status_code == 200, response.text
    by_the_contract(client, response.json(), "SourceLines")
    return response.json()


def resolve(client, library, source_id, start, end, **fields):
    ref = {"source_id": source_id, "start_line": start, "end_line": end}
    ref.update({key: value for key, value in fields.items() if key in ("content_sha256", "version")})
    body = {"source_ref": ref}
    body.update({key: value for key, value in fields.items() if key in ("context_lines", "quote")})
    response = client.post(RESOLVE.format(library_id=library["id"]), json=body)
    assert response.status_code == 200, response.text
    return response.json()


def failed(answer, error):
    assert answer["status"] == "failed", answer
    assert answer["content_hash_verified"] is False
    assert answer["error"] == error


# ---- the lines of a text source ----------------------------------------------------------------


def test_the_bytes_of_a_text_source_are_its_body(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    response = files_client.get(CONTENT.format(library_id=library["id"], source_id=source["id"]))
    assert response.status_code == 200, response.text
    assert response.content == BODY.encode("utf-8")
    assert response.headers["content-type"].startswith("application/octet-stream")


def test_the_lines_of_a_text_source_carry_their_number_in_the_file(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    said = lines_of(files_client, library, source, 2, 3)
    assert said["source_id"] == source["id"]
    assert said["path"] == source["path"]
    assert said["start_line"] == 2 and said["end_line"] == 3
    assert said["content_sha256"] == sha256(BODY.encode("utf-8"))
    offset = said["lines"][0]["file_line"] - said["lines"][0]["line"]
    assert offset > 0  # the front matter of the raw file and the empty line after it
    assert [line["line"] for line in said["lines"]] == [2, 3]
    assert [line["text"] for line in said["lines"]] == ["每周工作五天。", "法定节假日休息。"]
    assert all(line["page"] is None for line in said["lines"])
    assert files_client.app.state.libraries.get(library["id"]).revision() == 2  # the read wrote nothing


def test_a_range_that_is_not_the_body_is_invalid_input(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    place = CONTENT.format(library_id=library["id"], source_id=source["id"])
    problem(files_client.get(place, params={"start_line": 3}), 422, "invalid-input")
    problem(files_client.get(place, params={"end_line": 3}), 422, "invalid-input")
    problem(files_client.get(place, params={"start_line": 0, "end_line": 1}), 422, "invalid-input")
    problem(files_client.get(place, params={"start_line": 3, "end_line": 2}), 422, "invalid-input")
    problem(files_client.get(place, params={"start_line": 2, "end_line": 4}), 422, "invalid-input")
    problem(
        files_client.get(place, params={"start_line": 1, "end_line": "no"}),
        422,
        "invalid-input",
    )


def test_a_range_of_more_than_400_lines_is_invalid_input(files_client):
    library = made(files_client)
    long = "".join(f"line {number}\n" for number in range(1, 402)).encode("utf-8")
    source = upload(files_client, library["id"], "long.md", long)
    place = CONTENT.format(library_id=library["id"], source_id=source["id"])
    problem(files_client.get(place, params={"start_line": 1, "end_line": 401}), 422, "invalid-input")
    said = files_client.get(place, params={"start_line": 1, "end_line": 400}).json()
    assert len(said["lines"]) == 400


def test_a_source_that_is_not_there_is_not_found(files_client):
    library = made(files_client)
    upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    problem(
        files_client.get(
            CONTENT.format(library_id=library["id"], source_id=sha256(b"nowhere\n")),
            params={"start_line": 1, "end_line": 1},
        ),
        404,
        "source-not-found",
    )
    problem(
        files_client.get(CONTENT.format(library_id=library["id"], source_id=NOBODY)),
        404,
        "source-not-found",
    )


def test_a_raw_file_whose_front_matter_cannot_be_read_is_invalid_source_file(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    path = where(files_client, library) / source["path"]
    opening, rest = path.read_bytes().split(b"\n---\n\n", 1)
    path.write_bytes(opening + b"\n" + b"extra:\n  a: b\n" + b"---\n\n" + rest)
    place = CONTENT.format(library_id=library["id"], source_id=source["id"])
    problem(files_client.get(place, params={"start_line": 1, "end_line": 1}), 422, "invalid-source-file")
    problem(files_client.get(place), 422, "invalid-source-file")


# ---- a body that was changed by hand ------------------------------------------------------------


def test_a_body_changed_by_hand_reads_and_fails_its_check_until_the_next_write(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    path = where(files_client, library) / source["path"]
    path.write_bytes(path.read_bytes().replace("每周工作五天。".encode(), "每周工作六天。".encode()))
    on_disk = path.read_bytes()
    opening, body = on_disk.split(b"\n---\n\n", 1)
    said = lines_of(files_client, library, source, 1, 1)
    assert said["content_sha256"] == sha256(body)  # the body as it is on disk, not as it was stored
    failed(resolve(files_client, library, source["id"], 1, 1, quote=QUOTE), "content_hash_mismatch")
    upload(files_client, library["id"], "other.md", b"another upload\n")
    renewed = lines_of(files_client, library, source, 1, 3)
    assert renewed["content_sha256"] == sha256(body)  # sync renewed the recorded digest, the id holds
    assert "每周工作六天。" in renewed["lines"][1]["text"]
    checked = resolve(files_client, library, source["id"], 1, 1, quote=QUOTE)
    assert checked["status"] == "resolved" and checked["citation"] == {"ok": True}


# ---- a raw file stored by hand, without lore_ fields --------------------------------------------


def test_a_raw_file_stored_by_hand_is_read_and_checked_without_a_recorded_digest(files_client):
    library = made(files_client)
    held = files_client.app.state.libraries.get(library["id"])
    plain = '---\ntitle: "By hand"\n---\n\n一条手写的来源。\n第二行。\n'
    held.apply({"raw/notes/2026-12-01-hand.md": plain.encode("utf-8")}, "ingest", "by hand")
    source_id = sha256("一条手写的来源。\n第二行。\n".encode())
    said = lines_of(
        files_client,
        library,
        {"id": source_id, "path": "raw/notes/2026-12-01-hand.md"},
        1,
        2,
    )
    assert said["source_id"] == source_id
    checked = resolve(files_client, library, source_id, 1, 1, quote="一条手写的来源。")
    assert checked["citation"] == {"ok": True}  # no stored digest: rule 5 is not checked


# ---- resolve -------------------------------------------------------------------------------------


def test_a_resolve_gives_the_lines_and_the_revision_of_the_library(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    answer = resolve(files_client, library, source["id"], 2, 2)
    assert answer["status"] == "resolved"
    assert answer["library_id"] == library["id"]
    assert answer["version"] == 2  # the revision of the library, not a fixed 1
    assert answer["path"] == source["path"] and answer["filename"] == "rules.md"
    assert answer["start_line"] == 2 and answer["end_line"] == 2
    assert answer["line_count"] == 3
    assert answer["content_sha256"] == sha256(BODY.encode("utf-8"))
    assert answer["content_hash_verified"] is True
    assert answer["text"] == "每周工作五天。"
    assert [line["line"] for line in answer["lines"]] == [2]
    assert "citation" not in answer and "context" not in answer
    by_the_contract(files_client, answer, "ResolveResult")


def test_a_resolve_gives_the_context_asked_for(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    answer = resolve(files_client, library, source["id"], 2, 2, context_lines=5)
    assert answer["context"] == "全职员工每个工作日工作八小时。\n每周工作五天。\n法定节假日休息。"
    assert answer["context_start_line"] == 1 and answer["context_end_line"] == 3


def test_a_resolve_checks_the_quote_it_is_given(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    good = resolve(files_client, library, source["id"], 1, 1, quote=QUOTE)
    assert good["citation"] == {"ok": True}
    other = resolve(files_client, library, source["id"], 1, 1, quote="没有这样的一行字。")
    assert other["citation"]["ok"] is False
    assert other["citation"]["code"] == "quote_not_found"
    assert isinstance(other["citation"]["detail"], str) and other["citation"]["detail"]


def test_a_quote_over_more_than_50_lines_is_too_large_and_the_lines_are_given_all_the_same(files_client):
    """A citation covers at most 50 lines (citations.MAX_CITATION_LINES); reading covers 400. A
    resolve of 51 to 400 lines with a quote answers the lines and a citation that is not one."""
    library = made(files_client)
    long = "".join(f"第 {number} 行的内容。\n" for number in range(1, 121)).encode("utf-8")
    source = upload(files_client, library["id"], "long.md", long)
    answer = resolve(files_client, library, source["id"], 51, 110, quote="第 60 行的内容。")
    assert answer["status"] == "resolved" and len(answer["lines"]) == 60
    assert answer["citation"] == {
        "ok": False,
        "code": "range_too_large",
        "detail": "lines 51-110 are more than 50 lines",
    }
    without = resolve(files_client, library, source["id"], 51, 110)
    assert without["status"] == "resolved" and "citation" not in without


@pytest.mark.parametrize(
    ("start", "end", "error"),
    [(5, 2, "invalid_line_range"), (2, 4, "line_range_out_of_bounds"), (1, 401, "range_too_large")],
)
def test_a_reference_that_is_no_evidence_fails_by_its_reason(files_client, start, end, error):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    if error == "range_too_large":
        long = "\n".join(["行"] * 401).encode("utf-8")
        source = upload(files_client, library["id"], "long.md", long)
    failed(resolve(files_client, library, source["id"], start, end), error)


def test_a_source_that_is_not_there_fails_the_resolve(files_client):
    library = made(files_client)
    upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    failed(resolve(files_client, library, sha256(b"nowhere\n"), 1, 1), "source_not_found")


def test_a_resolve_is_422_when_the_request_is_not_one(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    place = RESOLVE.format(library_id=library["id"])
    problem(files_client.post(place, json={}), 422, "invalid-input")
    problem(
        files_client.post(place, json={"source_ref": {"start_line": 1, "end_line": 1}}),
        422,
        "invalid-input",
    )
    problem(
        files_client.post(
            place, json={"source_ref": {"source_id": source["id"], "start_line": "1", "end_line": 1}}
        ),
        422,
        "invalid-input",
    )
    problem(
        files_client.post(
            place,
            json={
                "source_ref": {"source_id": source["id"], "start_line": 1, "end_line": 1},
                "context_lines": 21,
            },
        ),
        422,
        "invalid-input",
    )
    problem(
        files_client.post(
            place,
            json={"source_ref": {"source_id": source["id"], "start_line": 1, "end_line": 1}, "quote": 7},
        ),
        422,
        "invalid-input",
    )
    problem(files_client.post(place, content=b"not json"), 400, "malformed-json")
    problem(
        files_client.post(place, content=b"{}", headers={"Content-Type": "application/json"}),
        422,
        "invalid-input",
    )  # a body of another media type than JSON is no JSON body


# ---- reading a single source within a character budget ---------------------------------------


def test_numbered_budget_includes_blank_lines_and_the_last_line(files_client):
    library = made(files_client)
    body = "甲\n\n乙\n末"
    record = upload(files_client, library["id"], "notes.md", body.encode())
    held = files_client.app.state.libraries.get(library["id"])
    source = held.read_source(record["path"])
    full = "L1|甲\nL2|\nL3|乙\nL4|末\n"
    assert _shown_text(held, record["path"]) == (full, 4)
    ranges, gaps = reading_ranges(source, len(full))
    assert not gaps
    assert [(r.start_line, r.end_line, r.text) for r in ranges] == [(1, 4, full)]
    ranges, gaps = reading_ranges(source, len(full) - 1)
    assert not gaps
    assert [(r.start_line, r.end_line) for r in ranges] == [(1, 3), (4, 4)]
    assert "".join(r.text for r in ranges) == full


def test_reading_prefers_a_heading_and_counts_the_tenth_line_in_full():
    source = RawSource("notes.md", "一\n二\n# 章\n三\n四\n", None, "current")
    ranges, gaps = reading_ranges(source, 18)
    assert not gaps
    assert [r.text for r in ranges] == ["L1|一\nL2|二\n", "L3|# 章\nL4|三\nL5|四\n"]
    source = RawSource("notes.md", "甲\n" * 10, None, "current")
    ranges, gaps = reading_ranges(source, 5)
    assert [r.start_line for r in ranges] == list(range(1, 10))
    assert [(g.start_line, g.end_line, g.reason) for g in gaps] == [(10, 10, "line_too_long")]
    ranges, gaps = reading_ranges(source, 6)
    assert not gaps
    assert ranges[-1].text == "L10|甲\n"


def test_a_long_line_leaves_a_gap_and_reading_resumes():
    source = RawSource("notes.md", "甲\n" + "长" * 10000 + "\n乙", None, "current")
    ranges, gaps = reading_ranges(source, 10)
    assert [r.text for r in ranges] == ["L1|甲\n", "L3|乙\n"]
    assert [(g.start_line, g.end_line, g.page, g.reason) for g in gaps] == [(2, 2, None, "line_too_long")]
    with pytest.raises(ValueError):
        reading_ranges(source, 0)


def test_explicit_header_context_is_counted_once_and_never_fills_a_gap():
    source = RawSource("table.md", "名称|值\n---|---\n甲|1\n乙|2\n丙|3", None, "current")
    full = "L1|名称|值\nL2|---|---\nL4|乙|2\nL5|丙|3\n"
    spans = [(4, 5), (1, 2), (2, 2), (4, 4)]
    assert show_ranges(source, spans, len(full)) == full
    with pytest.raises(ValueError):
        show_ranges(source, spans, len(full) - 1)
    for invalid in [(1, 6), (True, 2), (3, 2), (0, 1)]:
        with pytest.raises(ValueError):
            show_ranges(source, [invalid], len(full))
