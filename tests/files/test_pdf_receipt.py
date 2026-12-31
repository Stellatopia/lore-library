"""Finding one uploaded PDF again after the library moved on (Issue #63): the metadata of the
original ID keeps the version of its own upload while the library revision is ahead, the original
bytes are still the upload, and the resolved body rebuilds from two segments to the same digest.

The PDFs are generated here with reportlab, as ``tests/test_pdf_extract.py`` generates them. Real
Git in temporary directories, no database, no model.
"""

import hashlib

from test_pdf_extract import HELVETICA, pdf, text

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
CONTENT = SOURCES + "/{source_id}/content"
RESOLVE = SOURCES + "/resolve"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
COVER = text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"]))
TABLE = text((72, HELVETICA, ["Consolidated Statement", "Net revenue 1234567"]))
REPORT = pdf(COVER, TABLE)
AMOUNT = "Net revenue 1234567"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def made(client):
    response = client.post(COLLECTION, json={"name": "papers"})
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


def resolve(client, library_id, ref, **fields):
    body = {"source_ref": ref, **fields}
    response = client.post(RESOLVE.format(library_id=library_id), json=body)
    assert response.status_code == 200, response.text
    return response.json()


def ref_of(source_id, start, end, digest=None):
    ref = {"source_id": source_id, "start_line": start, "end_line": end}
    if digest is not None:
        ref["content_sha256"] = digest
    return ref


def test_the_first_file_keeps_its_version_and_its_original_bytes(files_client):
    """One file in, another in: the metadata of the first ID still says the version of its own
    upload, below the revision of the library now, and the original bytes are the upload."""
    library = made(files_client)
    report = ingested(files_client, library["id"], "annual-report.pdf", REPORT)
    assert report["id"] == report["sha256"] == sha256(REPORT)
    at_upload = ingested(files_client, library["id"], "notes.md", b"nothing to do with the report\n")
    assert at_upload["id"] != report["id"]

    again = files_client.get(SOURCE.format(library_id=library["id"], source_id=report["id"]))
    assert again.status_code == 200, again.text
    said = again.json()
    assert said["version"] == report["version"]  # the version of its own upload, not the library's
    now = files_client.get(COLLECTION + f"/{library['id']}").json()["revision"]
    assert now > said["version"]  # the second upload moved the library past the first file

    original = files_client.get(CONTENT.format(library_id=library["id"], source_id=report["id"]))
    assert original.status_code == 200, original.text
    assert original.content == REPORT  # the original interface, byte for byte


def test_the_resolved_body_rebuilds_from_two_segments_to_the_recorded_digest(files_client):
    """One first-line resolve holds the digest, the line count and the library revision; two
    adjacent, disjoint segments read with the same digest rebuild the whole body, and the amount
    sits on the second physical page. Nothing of the first answer is reused but the receipt."""
    library = made(files_client)
    report = ingested(files_client, library["id"], "annual-report.pdf", REPORT)
    ingested(files_client, library["id"], "notes.md", b"another material, to move the revision\n")

    receipt = resolve(files_client, library["id"], ref_of(report["id"], 1, 1))
    assert receipt["status"] == "resolved" and receipt["content_hash_verified"] is True
    digest = receipt["content_sha256"]
    count = receipt["line_count"]
    at_resolve = receipt["version"]
    assert digest != sha256(REPORT)  # the digest of the body, not of the original

    middle = count // 2
    first = resolve(files_client, library["id"], ref_of(report["id"], 1, middle, digest))
    second = resolve(files_client, library["id"], ref_of(report["id"], middle + 1, count, digest))
    assert first["status"] == "resolved" == second["status"]
    assert first["content_hash_verified"] and second["content_hash_verified"]
    assert first["version"] == at_resolve  # still the revision the receipt recorded

    lines = {line["line"]: line for line in first["lines"] + second["lines"]}
    assert sorted(lines) == list(range(1, count + 1))  # adjacent, disjoint, nothing missing
    rebuilt = "\n".join(lines[number]["text"] for number in range(1, count + 1))
    assert sha256(rebuilt.encode("utf-8")) == digest

    where = [line for line in lines.values() if AMOUNT in line["text"]]
    assert len(where) == 1 and where[0]["page"] == 2  # the amount is on the second physical page


def test_a_segment_holding_the_original_digest_is_refused_and_the_original_stands(files_client):
    """The digest of the original in a reference is not the digest of the body: the segment answers
    ``content_hash_mismatch`` and is no evidence, while the original bytes are still readable."""
    library = made(files_client)
    report = ingested(files_client, library["id"], "annual-report.pdf", REPORT)
    receipt = resolve(files_client, library["id"], ref_of(report["id"], 1, 1))
    count = receipt["line_count"]
    middle = count // 2

    refused = resolve(
        files_client,
        library["id"],
        ref_of(report["id"], middle + 1, count, sha256(REPORT)),
    )
    assert refused["status"] == "failed"
    assert refused["error"] == "content_hash_mismatch"
    assert refused["content_hash_verified"] is False

    body = receipt["content_sha256"]
    other = resolve(
        files_client, library["id"], ref_of(report["id"], 1, middle, digest=body)
    )
    assert other["status"] == "resolved"  # the segment with its own digest still reads
    original = files_client.get(CONTENT.format(library_id=library["id"], source_id=report["id"]))
    assert original.status_code == 200, original.text
    assert original.content == REPORT
