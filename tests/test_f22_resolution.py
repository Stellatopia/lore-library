"""LL-F22 SourceRef and resolution (CP2 T03; REF-01–04).

A reference names a source by UUID and an inclusive range of original LF-numbered lines. Malformed
input is 422; a schema-valid reference that is not valid evidence is HTTP 200 ``failed`` without
text; unavailable persistence is 503. Filename and stem are never an authority.
"""

import json
from uuid import uuid4

import httpx
import pytest
from psycopg import sql

from conftest import PREFIX, ROOT, UPLOAD_MEDIA, Service, assert_problem
from lore_library.migrate import apply

CONTRACT = json.loads((ROOT / "specs/contracts/knowledge-pipeline.openapi.json").read_text())
KIND = "urn:lorelibrary:problem:"
MAX_SPAN = 400


def deref(node):
    if isinstance(node, dict):
        if set(node) == {"$ref"}:
            value = CONTRACT
            for segment in node["$ref"][2:].split("/"):
                value = value[segment]
            return deref(value)
        return {key: deref(item) for key, item in node.items()}
    if isinstance(node, list):
        return [deref(item) for item in node]
    return node


def numbered(count):
    """``count`` LF-delimited lines without a final newline."""
    return "\n".join(f"line {number}" for number in range(1, count + 1)).encode()


def upload(client, library_id, name, content):
    response = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": name},
        content=content,
        headers=UPLOAD_MEDIA,
    )
    assert response.status_code == 201, response.text
    return response.json()


def resolve(client, library, context_lines=None, **ref):
    """The resolution result as served; contract conformance is asserted separately."""
    body = {"source_ref": ref}
    if context_lines is not None:
        body["context_lines"] = context_lines
    response = client.post(f"/v1/libraries/{library}/sources/resolve", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def lines(data, start, end):
    return "\n".join(data.decode().split("\n")[start - 1 : end])


@pytest.fixture
def owned_sources(libraries, content_cleanup):
    before = libraries._ids()
    yield
    content_cleanup([i for i in libraries._ids() - before if i in libraries.created])


def one_source(client, content=b"# Policy\n\n- Owner: Ada Lovelace\n- Limit: 2,500 USD\n- Review 2026\n"):
    library = libraries_of(client)
    return library, upload(client, library["id"], "POL-001.md", content), content


def libraries_of(client):
    response = client.post("/v1/libraries", json={"name": PREFIX + "resolve"})
    assert response.status_code == 201, response.text
    return response.json()


def canonical(meta, start, end):
    return {
        "library_id": meta["library_id"],
        "source_id": meta["id"],
        "version": 1,
        "filename": meta["filename"],
        "start_line": start,
        "end_line": end,
        "content_sha256": meta["sha256"],
    }


def assert_resolved(result, meta, content, start, end):
    assert result["status"] == "resolved" and result["content_hash_verified"] is True
    assert result["line_count"] == content.count(b"\n") + (0 if content.endswith(b"\n") else 1)
    assert result["text"] == lines(content, start, end)
    assert {k: result[k] for k in canonical(meta, start, end)} == canonical(meta, start, end)
    return result


def test_resolution_returns_the_canonical_reference_and_exact_original_lines(libraries, owned_sources):
    client = libraries.c
    library, meta, content = one_source(client)
    single = resolve(client, library["id"], source_id=meta["id"], start_line=4, end_line=4)
    assert_resolved(single, meta, content, 4, 4)
    assert single["text"] == "- Limit: 2,500 USD"
    assert set(single) == set(canonical(meta, 4, 4)) | {
        "status",
        "line_count",
        "content_hash_verified",
        "text",
    }
    full = resolve(client, library["id"], source_id=meta["id"], start_line=1, end_line=5)
    assert_resolved(full, meta, content, 1, 5)
    assert full["text"].endswith("- Review 2026")  # only the final LF separator is removed
    explicit = resolve(
        client,
        library["id"],
        source_id=meta["id"],
        start_line=2,
        end_line=3,
        version=1,
        content_sha256=meta["sha256"],
        library_id=library["id"],
        filename="any-display-name.md",
    )
    assert_resolved(explicit, meta, content, 2, 3)  # filename is display metadata only


def test_line_numbering_is_lf_delimited_and_preserves_carriage_returns(libraries, owned_sources):
    client = libraries.c
    library = libraries_of(client)
    content = b"alpha\r\nbeta\r\n\r\ngamma"
    meta = upload(client, library["id"], "CRLF.csv", content)
    result = resolve(client, library["id"], source_id=meta["id"], start_line=2, end_line=4)
    assert_resolved(result, meta, content, 2, 4)
    assert result["text"] == "beta\r\n\r\ngamma" and result["line_count"] == 4
    trailing = upload(client, library["id"], "trailing.md", b"x\ny\n")  # a final LF adds no empty line
    assert resolve(client, library["id"], source_id=trailing["id"], start_line=2, end_line=2)["text"] == "y"


def test_context_lines_are_bounded_and_report_their_actual_bounds(libraries, owned_sources):
    client = libraries.c
    library = libraries_of(client)
    content = numbered(6)
    meta = upload(client, library["id"], "numbered.md", content)
    plain = resolve(client, library["id"], source_id=meta["id"], start_line=3, end_line=3)
    assert "context" not in plain and "context_start_line" not in plain
    one = resolve(client, library["id"], 1, source_id=meta["id"], start_line=3, end_line=4)
    assert one["context"] == lines(content, 2, 5)
    assert (one["context_start_line"], one["context_end_line"]) == (2, 5)
    edge = resolve(client, library["id"], 20, source_id=meta["id"], start_line=6, end_line=6)
    assert edge["context"] == lines(content, 1, 6)
    assert (edge["context_start_line"], edge["context_end_line"]) == (1, 6)  # available neighbours only
    assert edge["text"] == "line 6"


def test_span_limit_is_400_inclusive_lines_without_truncation(libraries, owned_sources):
    client = libraries.c
    library = libraries_of(client)
    content = numbered(500)
    meta = upload(client, library["id"], "numbered.md", content)
    top = resolve(client, library["id"], source_id=meta["id"], start_line=51, end_line=450)
    assert_resolved(top, meta, content, 51, 450)  # 400 lines: accepted in full
    assert "truncated" not in top and len(top["text"].split("\n")) == MAX_SPAN
    too_long = resolve(client, library["id"], source_id=meta["id"], start_line=51, end_line=451)
    assert_failed(too_long, "range_too_large")
    out_of_bounds = resolve(client, library["id"], source_id=meta["id"], start_line=1, end_line=501)
    assert_failed(out_of_bounds, "line_range_out_of_bounds")  # out-of-bounds precedes range_too_large
    assert out_of_bounds["line_count"] if "line_count" in out_of_bounds else True


def assert_failed(result, error):
    assert result["status"] == "failed" and result["error"] == error, result
    assert result["content_hash_verified"] is False and "text" not in result


def test_schema_valid_but_invalid_evidence_fails_explicitly(libraries, owned_sources):
    client = libraries.c
    library, meta, _ = one_source(client)
    other = libraries_of(client)
    foreign = upload(client, other["id"], "POL-001.md", b"another library\n")
    good = {"source_id": meta["id"], "start_line": 1, "end_line": 1}
    cases = [
        ({**good, "start_line": 5, "end_line": 4}, "invalid_line_range"),
        ({**good, "start_line": 6, "end_line": 6}, "line_range_out_of_bounds"),
        ({**good, "start_line": 5, "end_line": 500}, "line_range_out_of_bounds"),
        ({**good, "version": 2}, "version_mismatch"),
        ({**good, "content_sha256": "0" * 64}, "content_hash_mismatch"),
        ({"source_id": str(uuid4()), "start_line": 1, "end_line": 1}, "source_not_found"),
        ({**good, "source_id": foreign["id"]}, "source_not_found"),  # indistinguishable from missing
    ]
    for ref, error in cases:
        result = resolve(client, library["id"], **ref)
        assert_failed(result, error)
        assert result["library_id"] == library["id"]
        if error == "source_not_found":
            assert "source_id" not in result and "filename" not in result


@pytest.mark.parametrize(
    "ref",
    [
        {"start_line": 1, "end_line": 1},
        {"doc_id": "POL-001", "start_line": 1, "end_line": 1},  # no stem or filename authority
        {"filename": "POL-001.md", "start_line": 1, "end_line": 1},
        {"source_id": "not-a-uuid", "start_line": 1, "end_line": 1},
        {"source_id": 42, "start_line": 1, "end_line": 1},
        {"source_id": "%s", "start_line": 1},
        {"source_id": "%s", "start_line": "4", "end_line": 4},
        {"source_id": "%s", "start_line": 4.0, "end_line": 4},
        {"source_id": "%s", "start_line": True, "end_line": 4},
        {"source_id": "%s", "start_line": -1, "end_line": 4},
        {"source_id": "%s", "start_line": 0, "end_line": 1},
        {"source_id": "%s", "start_line": 1, "end_line": 0},
        {"source_id": "%s", "start_line": 1, "end_line": 1, "version": 0},
        {"source_id": "%s", "start_line": 1, "end_line": 1, "version": "1"},
        {"source_id": "%s", "start_line": 1, "end_line": 1, "content_sha256": "abc"},
        {"source_id": "%s", "start_line": 1, "end_line": 1, "library_id": "not-a-uuid"},
        {"source_id": "%s", "start_line": 1, "end_line": 1, "filename": 7},
        {"source_id": "%s", "start_line": 1, "end_line": 1, "line_count": 5},
    ],
)
def test_schema_invalid_reference_is_invalid_input(libraries, owned_sources, ref):
    client = libraries.c
    library, meta, _ = one_source(client)
    body = {"source_ref": {k: (meta["id"] if v == "%s" else v) for k, v in ref.items()}}
    assert_problem(
        client.post(f"/v1/libraries/{library['id']}/sources/resolve", json=body), 422, KIND + "invalid-input"
    )


@pytest.mark.parametrize(
    "body",
    [
        {"source_ref": {"source_id": "%s", "start_line": 1, "end_line": 1}, "context_lines": 21},
        {"source_ref": {"source_id": "%s", "start_line": 1, "end_line": 1}, "context_lines": -1},
        {"source_ref": {"source_id": "%s", "start_line": 1, "end_line": 1}, "context_lines": "2"},
        {"source_ref": {"source_id": "%s", "start_line": 1, "end_line": 1}, "context_lines": True},
        {"source_ref": {"source_id": "%s", "start_line": 1, "end_line": 1}, "library_id": "%s"},
        {"source_ref": "POL-001"},
        {"source_ref": {"source_id": "%s", "start_line": 1, "end_line": 1}, "query": "x"},
        {"query": "x"},
        {},
        [1, 2],
    ],
)
def test_schema_invalid_request_is_invalid_input(libraries, owned_sources, body):
    client = libraries.c
    library, meta, _ = one_source(client)
    payload = json.loads(json.dumps(body).replace("%s", meta["id"]))
    assert_problem(
        client.post(f"/v1/libraries/{library['id']}/sources/resolve", json=payload),
        422,
        KIND + "invalid-input",
    )


@pytest.mark.parametrize("path", ["/wiki/notes.md", "/wiki/", "/wiki/01_notes.md"])
def test_invalid_wiki_filename_syntax_is_invalid_input(libraries, path):
    library = libraries.create(PREFIX + "wiki-name").json()
    assert_problem(libraries.c.get(f"/v1/libraries/{library['id']}{path}"), 422, KIND + "invalid-input")
    assert_problem(
        libraries.c.get(f"/v1/libraries/{library['id']}/wiki/01-missing.md"), 404, KIND + "wiki-not-found"
    )


def test_same_filename_sources_are_told_apart_by_uuid(libraries, owned_sources):
    client = libraries.c
    library = libraries_of(client)
    first = upload(client, library["id"], "notes.md", b"first original\n")
    second = upload(client, library["id"], "notes.md", b"second original\n")
    assert first["id"] != second["id"] and first["sha256"] != second["sha256"]
    for meta in (first, second):
        assert resolve(client, library["id"], source_id=meta["id"], start_line=1, end_line=1)["text"] == (
            "first original" if meta is first else "second original"
        )
    swapped = resolve(
        client, library["id"], source_id=first["id"], start_line=1, end_line=1, filename=second["filename"]
    )
    assert swapped["filename"] == first["filename"]
    unknown = str(uuid4())
    assert_problem(
        client.post(
            f"/v1/libraries/{unknown}/sources/resolve",
            json={"source_ref": {"source_id": first["id"], "start_line": 1, "end_line": 1}},
        ),
        404,
        KIND + "library-not-found",
    )


@pytest.mark.admin
def test_unavailable_persistence_is_reported_as_such(disposable):
    d = disposable()
    apply(d.admin_dsn)
    service = Service(d.runtime_dsn)
    service.start()
    try:
        with httpx.Client(base_url=service.base_url, timeout=20) as c:
            library = c.post("/v1/libraries", json={"name": "resolve"}).json()
            body = {"source_ref": {"source_id": str(uuid4()), "start_line": 1, "end_line": 1}}
            assert_problem(
                c.post(f"/v1/libraries/{library['id']}/sources/resolve", json=body),
                503,
                KIND + "persistence-unavailable",
            )  # no source root: storage is unavailable
            limit = sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}")
            role = sql.Identifier(d.role)
            d.admin.execute(limit.format(role, sql.Literal(0)))
            d.admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE usename = %s AND pid <> pg_backend_pid()",
                (d.role,),
            )
            assert_problem(
                c.post(f"/v1/libraries/{library['id']}/sources/resolve", json=body),
                503,
                KIND + "persistence-unavailable",
            )
            assert_problem(
                c.post(f"/v1/libraries/{library['id']}/search", json={"query": "x"}),
                503,
                KIND + "persistence-unavailable",
            )
            d.admin.execute(limit.format(role, sql.Literal(5)))
    finally:
        service.stop()


def test_explicit_library_id_must_match_the_route(libraries, owned_sources):
    client = libraries.c
    library, meta, content = one_source(client)
    other = libraries_of(client)
    assert_resolved(
        resolve(
            client, library["id"], source_id=meta["id"], start_line=1, end_line=1, library_id=library["id"]
        ),
        meta,
        content,
        1,
        1,
    )
    assert_problem(
        client.post(
            f"/v1/libraries/{library['id']}/sources/resolve",
            json={
                "source_ref": {
                    "source_id": meta["id"],
                    "start_line": 1,
                    "end_line": 1,
                    "library_id": other["id"],
                }
            },
        ),
        422,
        KIND + "invalid-input",
    )
