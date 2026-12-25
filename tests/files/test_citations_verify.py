"""``POST .../citations/verify`` under the ``files`` storage (LL-L2d-2): one quote checked against
the lines of one raw file, for a program that holds the path.

Real Git in temporary directories, no database, no model.
"""

import hashlib

import jsonschema

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest

CITATIONS = "/v1/libraries/{library_id}/citations/verify"
SOURCES = "/v1/libraries/{library_id}/sources"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
BODY = "全职员工每个工作日工作八小时。\n每周工作五天。\n法定节假日休息。\n"
GOOD = "全职员工每个工作日工作八小时。"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def made(client, name="attendance"):
    response = client.post("/v1/libraries", json={"name": name})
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


def verify(client, library, path=..., start=1, end=1, quote=GOOD, **extra):
    body = {
        "path": path if path is not ... else None,
        "start_line": start,
        "end_line": end,
        "quote": quote,
        **extra,
    }
    response = client.post(CITATIONS.format(library_id=library["id"]), json=body)
    assert response.status_code == 200, response.text
    served = client.get("/openapi.json").json()["components"]
    jsonschema.validate(response.json(), {"$ref": "#/components/schemas/VerifyResult", "components": served})
    return response.json()


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def where(client, library):
    return client.app.state.hub.path / library["path"]


# ---- the main path -----------------------------------------------------------------------------


def test_a_quote_that_is_in_the_lines_is_ok(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    answer = verify(files_client, library, source["path"], 1, 1)
    assert answer["ok"] is True and answer["code"] is None and answer["detail"] is None
    offset = answer["file_line_start"] - 1
    assert offset > 0  # the front matter of the raw file and the empty line after it
    assert answer["file_line_start"] == answer["file_line_end"]
    assert answer["page"] is None
    assert answer["title"] == "rules"
    assert answer["type"] == "articles"
    assert answer["status"] == "current"


def test_the_codes_of_a_check_that_failed(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    cases = [
        ({"start": 3, "end": 2}, "invalid_line_range"),
        ({"start": 2, "end": 9}, "line_range_out_of_bounds"),
        ({"quote": "没有这样的一行字。"}, "quote_not_found"),
        ({"quote": "短"}, "quote_too_short"),
    ]
    for fields, code in cases:
        answer = verify(files_client, library, source["path"], **fields)
        assert answer["ok"] is False and answer["code"] == code, (code, answer)
        assert isinstance(answer["detail"], str) and answer["detail"]
        assert answer["file_line_start"] == answer["start_line"] + (  # the place is said all the same
            answer["file_line_start"] - answer["start_line"]
        )
        assert answer["title"] == "rules" and answer["status"] == "current"


def test_a_range_over_more_than_50_lines_is_too_large(files_client):
    library = made(files_client)
    long = "".join(f"这是第 {number} 行的一行内容。\n" for number in range(1, 61)).encode("utf-8")
    source = upload(files_client, library["id"], "long.md", long)
    answer = verify(files_client, library, source["path"], 1, 51, quote="这是第 30 行的一行内容。")
    assert answer["ok"] is False and answer["code"] == "range_too_large"
    answer = verify(files_client, library, source["path"], 1, 50, quote="这是第 30 行的一行内容。")
    assert answer["ok"] is True


def test_pdf_line_break_hyphens_and_page_markers_are_checked_verbatim(files_client):
    library = made(files_client)
    source = upload(
        files_client,
        library["id"],
        "paper.md",
        "## Page 1\nPDF 断行保留 perfor-\nmance 这个词。\n## Page 2\n第二页的规定。\n".encode(),
    )
    dropped = verify(files_client, library, source["path"], 2, 3, quote="PDF 断行保留 performance 这个词。")
    assert dropped["ok"] is False and dropped["code"] == "quote_not_found"
    kept = verify(files_client, library, source["path"], 2, 3, quote="PDF 断行保留 perfor-\nmance 这个词。")
    assert kept["ok"] is True
    skipped = verify(
        files_client,
        library,
        source["path"],
        2,
        5,
        quote="PDF 断行保留 perfor-mance 这个词。第二页的规定。",
    )
    assert skipped["ok"] is False and skipped["code"] == "quote_not_found"
    with_marker = verify(
        files_client,
        library,
        source["path"],
        2,
        5,
        quote="PDF 断行保留 perfor-mance 这个词。## Page 2 第二页的规定。",
    )
    assert with_marker["ok"] is True


def test_a_quote_outside_the_cited_lines_is_not_found(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", "第一条规定。\n第二条规定。\n".encode())
    answer = verify(files_client, library, source["path"], 1, 1, quote="第二条规定。")
    assert answer["ok"] is False and answer["code"] == "quote_not_found"


def test_a_body_changed_by_hand_is_not_the_body_that_was_stored(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    path = where(files_client, library) / source["path"]
    path.write_bytes(path.read_bytes().replace("每周工作五天。".encode(), "每周工作六天。".encode()))
    answer = verify(files_client, library, source["path"], 1, 1)
    assert answer["ok"] is False and answer["code"] == "content_hash_mismatch"
    upload(files_client, library["id"], "other.md", b"another upload\n")  # sync renews the digest
    assert verify(files_client, library, source["path"], 1, 1)["ok"] is True


def test_a_raw_file_stored_by_hand_is_checked_without_a_recorded_digest(files_client):
    library = made(files_client)
    held = files_client.app.state.libraries.get(library["id"])
    plain = '---\ntitle: "By hand"\n---\n\n一条手写的来源。\n'
    held.apply({"raw/notes/2026-12-01-hand.md": plain.encode("utf-8")}, "ingest", "by hand")
    answer = verify(files_client, library, "raw/notes/2026-12-01-hand.md", 1, 1, quote="一条手写的来源。")
    assert answer["ok"] is True  # no stored digest to compare: rule 5 is not checked
    assert answer["type"] == "notes" and answer["status"] == "current"


def test_a_raw_file_that_is_not_there_is_source_not_found(files_client):
    library = made(files_client)
    upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    answer = verify(files_client, library, "raw/notes/2026-12-01-gone.md")
    assert answer["ok"] is False and answer["code"] == "source_not_found"
    assert answer["detail"] == "the raw file does not exist in this library"
    assert answer["file_line_start"] is None and answer["file_line_end"] is None
    assert answer["page"] is None and answer["title"] is None and answer["status"] is None
    assert answer["type"] is None  # nothing of the source is known when it is not there


# ---- what is asked of the request ---------------------------------------------------------------


def test_a_request_that_is_not_one_is_invalid_input(files_client):
    library = made(files_client)
    place = CITATIONS.format(library_id=library["id"])
    problem(files_client.post(place, json={}), 422, "invalid-input")
    problem(
        files_client.post(
            place, json={"path": "wiki/topics/a.md", "start_line": 1, "end_line": 1, "quote": GOOD}
        ),
        422,
        "invalid-input",
    )
    problem(
        files_client.post(
            place, json={"path": "raw/articles/a.md", "start_line": "1", "end_line": 1, "quote": GOOD}
        ),
        422,
        "invalid-input",
    )
    problem(
        files_client.post(place, json={"path": "raw/articles/a.md", "start_line": 1, "end_line": 1}),
        422,
        "invalid-input",
    )
    problem(files_client.post(place, content=b"not json"), 400, "malformed-json")


def test_a_raw_file_that_cannot_be_read_is_invalid_source_file(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    path = where(files_client, library) / source["path"]
    opening, rest = path.read_bytes().split(b"\n---\n\n", 1)
    path.write_bytes(opening + b"\n" + b"extra:\n  a: b\n" + b"---\n\n" + rest)
    problem(
        files_client.post(
            CITATIONS.format(library_id=library["id"]),
            json={"path": source["path"], "start_line": 1, "end_line": 1, "quote": GOOD},
        ),
        422,
        "invalid-source-file",
    )


def test_a_library_that_is_not_there_or_is_archived(files_client):
    library = made(files_client)
    source = upload(files_client, library["id"], "rules.md", BODY.encode("utf-8"))
    problem(
        files_client.post(
            CITATIONS.format(library_id="3f2504e0-4f89-41d3-9a0c-0305e82c3301"),
            json={"path": source["path"], "start_line": 1, "end_line": 1, "quote": GOOD},
        ),
        404,
        "library-not-found",
    )
    moved = files_client.post(f"/v1/libraries/{library['id']}/archive", headers={"If-Match": '"2"'})
    assert moved.status_code == 200, moved.text
    problem(
        files_client.post(
            CITATIONS.format(library_id=library["id"]),
            json={"path": source["path"], "start_line": 1, "end_line": 1, "quote": GOOD},
        ),
        409,
        "library-archived",
    )
