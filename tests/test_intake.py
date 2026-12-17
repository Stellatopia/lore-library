"""LL #62: one intake for an owner's file and for an external Agent's submission, at the real entry.

Real service in CI (PostgreSQL, managed source root, served routes). The model is not used. The
data is one invented statement. ``tests/test_intake_unit.py`` covers the same decisions against
doubles at the storage boundary, and runs without a database.
"""

import pytest

from conftest import UPLOAD_MEDIA
from lore_library.locate import digest, locate
from lore_library.sources import MAX_BYTES

AGENT = {"Submission": "agent"}

TEXT = b"# Kite Works \xe2\x80\x94 Year 9 (synthetic)\n\nRevenue was -1,234.50 thousand.\n"
OTHER = b"# Kite Works \xe2\x80\x94 Year 9, corrected (synthetic)\n\nRevenue was -1,235.00 thousand.\n"
CSV = (
    b"item,note,amount\r\n"
    b'"Revenue","Tools, garden","-1,234.50"\r\n'
    b'"Operating income","two\nlines","+0.10"\r\n'
)
JSONL = b'{"item": "Revenue", "amount": -1234.50}\n{"item": "Tax", "amount": -7}\n'


def upload(rig, library_id, name, content, **headers):
    return rig.c.post(
        rig.url(library_id) + "/sources",
        params={"filename": name},
        content=content,
        headers={**UPLOAD_MEDIA, **headers},
    )


def listed(rig, library_id):
    response = rig.c.get(rig.url(library_id) + "/sources")
    assert response.status_code == 200, response.text
    return response.json()["items"]


@pytest.mark.usefixtures("fresh")
def test_a_file_and_an_agent_submission_of_the_same_text_are_one_stored_original(rigs):
    rig = rigs("ll62-intake")
    lid = rig.library()["id"]

    direct = upload(rig, lid, "report.md", TEXT)
    assert direct.status_code == 201, direct.text
    assert direct.headers["location"].endswith("/sources/" + direct.json()["id"])
    assert (direct.headers["provision"], direct.headers["source-reused"]) == ("direct", "false")
    assert direct.headers["source-digest"] == digest(TEXT) == direct.json()["sha256"]

    submitted = upload(rig, lid, "report-again.md", TEXT, **AGENT, Digest="sha-256=" + digest(TEXT))
    assert submitted.status_code == 201, submitted.text
    assert submitted.json()["id"] == direct.json()["id"]  # a retry does not publish a second copy
    assert (submitted.headers["provision"], submitted.headers["source-reused"]) == ("agent", "true")
    assert [item["id"] for item in listed(rig, lid)] == [direct.json()["id"]]
    stored = rig.c.get(rig.url(lid) + f"/sources/{direct.json()['id']}/content")
    assert stored.status_code == 200 and stored.content == TEXT


@pytest.mark.usefixtures("fresh")
def test_an_agent_submission_with_a_wrong_digest_or_an_unknown_marker_stores_nothing(rigs):
    rig = rigs("ll62-intake-digest")
    lid = rig.library()["id"]
    wrong = upload(rig, lid, "report.md", TEXT, **AGENT, Digest="sha-256=" + digest(OTHER))
    assert wrong.status_code == 422 and wrong.json()["title"] == "Invalid input"
    bare = upload(rig, lid, "report.md", TEXT, **AGENT, Digest="sha-256=not-a-digest")
    assert bare.status_code == 422
    unknown = upload(rig, lid, "report.md", TEXT, **{"Submission": "anything"})
    assert unknown.status_code == 422
    assert listed(rig, lid) == []
    # The ordinary upload is unchanged: no marker and no digest needed.
    assert upload(rig, lid, "report.md", TEXT).status_code == 201


@pytest.mark.usefixtures("fresh")
def test_the_size_limit_is_unchanged_for_an_agent_submission(rigs):
    rig = rigs("ll62-intake-limit")
    lid = rig.library()["id"]
    too_large = b"x" * (MAX_BYTES + 1)
    refused = upload(rig, lid, "big.md", too_large, **AGENT, Digest=digest(too_large))
    assert refused.status_code == 413 and refused.json()["title"] == "Source too large"
    assert listed(rig, lid) == []
    at_limit = b"x" * MAX_BYTES
    accepted = upload(rig, lid, "edge.md", at_limit, **AGENT, Digest=digest(at_limit))
    assert accepted.status_code == 201, accepted.text


@pytest.mark.usefixtures("fresh")
def test_the_same_file_name_with_other_bytes_is_a_second_source(rigs):
    rig = rigs("ll62-intake-names")
    lid = rig.library()["id"]
    first = upload(rig, lid, "report.md", TEXT).json()
    second = upload(rig, lid, "report.md", OTHER, **AGENT, Digest=digest(OTHER)).json()
    assert first["id"] != second["id"] and first["sha256"] != second["sha256"]
    assert {item["id"] for item in listed(rig, lid)} == {first["id"], second["id"]}
    for record, content in [(first, TEXT), (second, OTHER)]:
        stored = rig.c.get(rig.url(lid) + f"/sources/{record['id']}/content")
        assert stored.content == content


# -- LL #63: what the stored formats can locate, and what the entry cannot store ----------------


@pytest.mark.usefixtures("fresh")
def test_located_statements_of_stored_csv_jsonl_and_md_resolve_through_the_service(rigs):
    rig = rigs("ll63-locate")
    lid = rig.library()["id"]
    cases = [
        ("statement.csv", CSV, {"kind": "csv", "record": 2, "field": 3}, "-1,234.50"),
        ("statement.csv", CSV, {"kind": "csv", "record": 3, "field": 2}, "two\nlines"),
        ("statement.csv", CSV, {"kind": "csv", "record": 3, "field": 3}, "+0.10"),
        ("lines.jsonl", JSONL, {"kind": "jsonl", "line": 1, "key": "amount"}, "-1234.50"),
        ("lines.jsonl", JSONL, {"kind": "jsonl", "line": 2, "key": "amount"}, "-7"),
        (
            "report.md",
            TEXT,
            {"kind": "text", "fragment": "Revenue was -1,234.50 thousand."},
            "Revenue was -1,234.50 thousand.",
        ),
    ]
    uploaded = {}
    for name, content in sorted({(name, content) for name, content, _, _ in cases}):
        response = upload(rig, lid, name, content)
        assert response.status_code == 201, response.text
        uploaded[name] = response.json()
    for name, content, locator, expected in cases:
        record = uploaded[name]
        stored = rig.c.get(rig.url(lid) + f"/sources/{record['id']}/content")
        assert stored.content == content and digest(stored.content) == record["sha256"]
        found = locate(stored.content, locator)
        assert found["text"] == expected  # exact: sign, decimals and separators as written
        resolved = rig.resolve(
            lid, source_id=record["id"], start_line=found["start_line"], end_line=found["end_line"]
        ).json()
        assert resolved["status"] == "resolved" and resolved["content_hash_verified"] is True
        assert found["text"] in resolved["text"].replace("\r", "")  # the located span inside the served lines


@pytest.mark.usefixtures("fresh")
def test_txt_json_and_html_have_no_stored_definition_and_are_refused_at_the_entry(rigs):
    """Evidence of the block: the stored format is one of md, csv, jsonl, by a database constraint.

    Connecting TXT, JSON or HTML needs that constraint and the upload contract to change first,
    which this batch may not do. The locating of their content is covered on bytes in
    ``tests/test_locate.py``.
    """
    rig = rigs("ll63-blocked-formats")
    lid = rig.library()["id"]
    for name, content in [
        ("notes.txt", b"Revenue was -1,234.50 thousand.\n"),
        ("data.json", b'{"amount": -1234.50}\n'),
        ("page.html", b"<html><body><p>Revenue was -1,234.50 thousand.</p></body></html>\n"),
    ]:
        refused = upload(rig, lid, name, content)
        assert refused.status_code == 415, refused.text
        assert refused.json()["title"] == "Unsupported media type"
    assert listed(rig, lid) == []
