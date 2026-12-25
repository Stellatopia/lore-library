"""The routes of the sources under the ``files`` storage (LL-L2d-1c): ingesting one text upload,
listing the sources and reading one.

The tests ask the service the way a caller does, then look at what the library and its repository
hold. They use real Git in temporary directories and no database.
"""

import hashlib
import threading
import time
from datetime import date

import jsonschema
import pytest
from library_tools import git

from files.files_tools import (
    files_client,  # noqa: F401 - the fixture, imported for pytest
)
from lore_library.files_api import check_upload, check_validity
from lore_library.files_versions import CURRENT_PAST_DETAIL
from lore_library.problems import Problem
from lore_library.sources import MAX_BYTES

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
FIELDS = {
    "id",
    "library_id",
    "filename",
    "format",
    "version",
    "byte_size",
    "sha256",
    "created_at",
    "path",
    "type",
    "line_count",
    "status",
    "valid_from",
    "valid_until",
    "reason",
    "supersedes",
    "superseded_by",
}
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
NOBODY = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"  # a well-formed id, that of no library of the tests
FIRST = b"first line\nsecond line\n"
SECOND = b"a,b\n1,2\n"
THIRD = b'{"one": 1}\n{"two": 2}\n'
TOO_MANY_DIGITS = "9" * 5000  # beyond Python's 4300-digit limit for int(string)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def made(client, name="attendance", **values):
    """A library made through the service."""
    response = client.post(COLLECTION, json={"name": name, **values})
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, library_id, filename, data, **parameters):
    return client.post(
        f"{SOURCES.format(library_id=library_id)}",
        params={"filename": filename, **parameters},
        content=data,
        headers=OCTET_STREAM,
    )


def ingested(client, library_id, filename, data):
    """One upload that is meant to succeed: the source it answered."""
    response = upload(client, library_id, filename, data)
    assert response.status_code == 201, response.text
    assert response.headers["location"] == f"{SOURCES.format(library_id=library_id)}/{sha256(data)}"
    body = response.json()
    assert set(body) == FIELDS, body
    by_the_contract(client, body, "Source")
    return body


def listed(client, library, **parameters):
    response = client.get(SOURCES.format(library_id=library["id"]), params=parameters)
    assert response.status_code == 200, response.text
    by_the_contract(client, response.json(), "SourcePage")
    return response.json()


def read(client, library, source_id):
    response = client.get(SOURCE.format(library_id=library["id"], source_id=source_id))
    assert response.status_code == 200, response.text
    by_the_contract(client, response.json(), "Source")
    return response.json()


def by_the_contract(client, body, schema):
    """Whether ``body`` is what the served contract says a ``schema`` is."""
    served = client.get("/openapi.json").json()
    jsonschema.validate(body, {"$ref": f"#/components/schemas/{schema}", "components": served["components"]})


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def where(client, library):
    return client.app.state.hub.path / library["path"]


def commits(client, library):
    """The subjects of the commits of the library, newest first."""
    log = git("log", "--oneline", cwd=where(client, library))
    return [line.split(" ", 1)[1] for line in log.splitlines()]


def ingest_commits(client, library):
    """Every commit of the library that says ``ingest``, and the raw files it carries.

    ``git log`` is asked for ``\\0<sha>\\0<subject>`` of every commit and the files of it, so the
    parts the whole output splits at the NULs into are one commit each.
    """
    story = {}
    log = git("log", "--format=%x00%H%x00%s", "--name-only", cwd=where(client, library))
    for part in log.split("\0")[1:]:
        lines = [line for line in part.split("\n") if line]
        if not lines:
            continue
        subject = lines[0]  # the part after the second NUL begins with the subject
        if subject.startswith("ingest"):
            story[subject] = [
                name for name in lines[1:] if name.startswith("raw/") and not name.endswith("_index.md")
            ]
    return story


# ---- the main path: ingest, list, read --------------------------------------------------------


def test_an_upload_is_one_commit_and_is_listed_and_read(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "Rules.md", FIRST)
    assert library["revision"] == 1
    assert source == {
        "id": sha256(FIRST),
        "library_id": library["id"],
        "filename": "Rules.md",
        "format": "md",
        "version": 2,  # the commit of the upload is the second of the library
        "byte_size": (where(files_client, library) / source["path"]).stat().st_size,
        "sha256": sha256(FIRST),
        "created_at": source["created_at"],  # the day of the ingestion, at midnight
        "path": source["path"],  # below raw/articles/, named by the day and the name
        "type": "articles",
        "line_count": 2,
        "status": "current",
        "valid_from": None,
        "valid_until": None,
        "reason": None,
        "supersedes": [],
        "superseded_by": None,
    }
    assert source["path"].startswith(f"raw/articles/{source['created_at'][:10]}-rules.md")
    assert source["created_at"].endswith("T00:00:00Z")
    assert commits(files_client, library) == ["ingest: Rules.md", "init: attendance"]
    assert git("status", "--porcelain", cwd=where(files_client, library)) == ""
    assert listed(files_client, library) == {"items": [source], "next_offset": None}
    assert read(files_client, library, sha256(FIRST)) == source


def test_the_same_bytes_again_are_200_and_write_nothing(files_client):
    library = made(files_client)
    first = ingested(files_client, library["id"], "Rules.md", FIRST)
    response = upload(files_client, library["id"], "Rules.md", FIRST)
    assert response.status_code == 200, response.text
    assert "location" not in response.headers
    assert response.json() == first  # the same answer as the first time
    assert files_client.app.state.libraries.get(library["id"]).revision() == 2
    assert commits(files_client, library) == ["ingest: Rules.md", "init: attendance"]
    assert listed(files_client, library) == {"items": [first], "next_offset": None}


def test_a_source_that_is_not_there_is_not_found(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "Rules.md", FIRST)
    body = problem(
        files_client.get(SOURCE.format(library_id=library["id"], source_id=sha256(b"nowhere\n"))),
        404,
        "source-not-found",
    )
    assert body["detail"].startswith("source-not-found: ")
    assert read(files_client, library, sha256(FIRST))["id"] == source["id"]


def test_a_text_upload_goes_where_its_extension_puts_it(files_client):
    library = made(files_client)
    one = ingested(files_client, library["id"], "rules.md", FIRST)
    two = ingested(files_client, library["id"], "table.csv", SECOND)
    three = ingested(files_client, library["id"], "lines.jsonl", THIRD)
    assert [source["type"] for source in (one, two, three)] == ["articles", "data", "data"]
    assert [source["format"] for source in (one, two, three)] == ["md", "csv", "jsonl"]
    assert two["path"].startswith("raw/data/") and three["path"].startswith("raw/data/")
    page = listed(files_client, library)
    # by the day each was ingested, then by name: articles before data, lines before table
    assert [item["id"] for item in page["items"]] == [one["id"], three["id"], two["id"]]
    assert "warnings" not in page
    for source in (one, two, three):
        assert read(files_client, library, source["id"]) == source


def test_a_listing_is_paged_as_under_postgres(files_client):
    library = made(files_client)
    sources = [
        ingested(files_client, library["id"], name, data)
        for name, data in (("one.md", b"one\n"), ("two.md", b"two\n"), ("three.md", b"three\n"))
    ]
    ordered = [sources[0], sources[2], sources[1]]  # by name: one, three, two
    first = listed(files_client, library, limit=2)
    assert first == {"items": ordered[:2], "next_offset": 2}
    assert listed(files_client, library, offset=2) == {"items": ordered[2:], "next_offset": None}
    assert listed(files_client, library, offset=3) == {"items": [], "next_offset": None}


@pytest.mark.parametrize("parameter", ["limit", "offset"])
def test_a_listing_parameter_of_too_many_digits_is_invalid_input_and_writes_nothing(files_client, parameter):
    """#344: a decimal string beyond what Python parses as an int is 422, never 500."""
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", FIRST)
    page = listed(files_client, library)
    assert set(page) == {"items", "next_offset"}
    assert page == {"items": [source], "next_offset": None}
    revision = files_client.get(f"{COLLECTION}/{library['id']}").json()["revision"]
    history = commits(files_client, library)
    response = files_client.get(SOURCES.format(library_id=library["id"]), params={parameter: TOO_MANY_DIGITS})
    problem(response, 422, "invalid-input")
    assert listed(files_client, library) == page
    assert files_client.get(f"{COLLECTION}/{library['id']}").json()["revision"] == revision
    assert commits(files_client, library) == history
    assert git("status", "--porcelain", cwd=where(files_client, library)) == ""
    assert listed(files_client, library, **{parameter: "1" if parameter == "limit" else "0"}) == {
        "items": [source],
        "next_offset": None,
    }
    assert listed(files_client, library, limit=100, offset=2147483647) == {
        "items": [],
        "next_offset": None,
    }


def test_a_file_stored_by_hand_is_listed_under_its_own_name(files_client):
    """A file llm-wiki or Kover put below raw/ names no lore_ fields: its own name and extension
    stand in, and its id is the digest of its body."""
    library = made(files_client)
    libraries = files_client.app.state.libraries
    plain = '---\ntitle: "By hand"\n---\n\nhand body\n'
    held = libraries.get(library["id"])  # the one object the service holds
    held.apply({"raw/notes/2026-12-01-hand.md": plain.encode("utf-8")}, "ingest", "by hand")
    by_hand = listed(files_client, library)["items"][0]
    assert by_hand["filename"] == "2026-12-01-hand.md" and by_hand["format"] == "md"
    assert by_hand["id"] == by_hand["sha256"] == sha256(b"hand body\n")
    assert by_hand["type"] == "notes" and by_hand["status"] == "current"
    assert by_hand["created_at"] is None  # the file names no day: the route does not invent one
    assert read(files_client, library, by_hand["id"]) == by_hand


# ---- the whole shortest way (the acceptance walkthrough) ---------------------------------------


def test_the_shortest_way_from_making_a_library_to_reading_a_source(files_client):
    library = made(files_client, title="考勤", description="谁在，什么时候")
    one = ingested(files_client, library["id"], "rules.md", FIRST)
    two = ingested(files_client, library["id"], "table.csv", SECOND)
    three = ingested(files_client, library["id"], "lines.jsonl", THIRD)
    assert files_client.app.state.libraries.get(library["id"]).revision() == 4
    assert commits(files_client, library) == [
        "ingest: lines.jsonl",
        "ingest: table.csv",
        "ingest: rules.md",
        "init: attendance",
    ]
    changed = files_client.patch(
        COLLECTION + f"/{library['id']}",
        json={"title": "考勤制度", "description": "每天八小时"},
        headers={"If-Match": '"4"'},
    )
    assert changed.status_code == 200 and changed.json()["revision"] == 5, changed.text
    assert [found["name"] for found in files_client.get(COLLECTION).json()["items"]] == ["attendance"]
    assert files_client.get(COLLECTION + f"/{library['id']}").json()["title"] == "考勤制度"
    moved = files_client.post(COLLECTION + f"/{library['id']}/archive", headers={"If-Match": '"5"'})
    assert moved.status_code == 200 and moved.json()["status"] == "archived", moved.text
    assert moved.json()["revision"] == 6
    restored = files_client.post(COLLECTION + f"/{library['id']}/restore", headers={"If-Match": '"6"'})
    assert restored.status_code == 200 and restored.json()["revision"] == 7, restored.text
    page = listed(files_client, library)
    assert [item["id"] for item in page["items"]] == [one["id"], three["id"], two["id"]]
    assert read(files_client, library, one["id"]) == one


# ---- what is committed before and what is left alone --------------------------------------------


def test_what_others_left_uncommitted_is_committed_by_the_upload_alone(files_client):
    """The upload commits first what Kover or another agent left, in one commit of its own, and
    then ingests: two commits, and a clean work tree afterwards. A read commits nothing."""
    library = made(files_client)
    ingested(files_client, library["id"], "rules.md", FIRST)
    root = where(files_client, library)
    (root / "notes.md").write_text("kept by hand\n", encoding="utf-8")
    raw = root / "raw/articles" / listed(files_client, library)["items"][0]["path"].rsplit("/", 1)[-1]
    opening, body = raw.read_bytes().split(b"\n---\n\n", 1)  # the body grows: the front matter stays
    raw.write_bytes(opening + b"\n---\n\n" + body + b"one line more\n")
    assert upload(files_client, library["id"], "table.csv", SECOND).status_code == 201
    assert commits(files_client, library) == [
        "ingest: table.csv",
        "sync: 2 files changed outside LoreLibrary",
        "ingest: rules.md",
        "init: attendance",
    ]
    assert "kept by hand" in git("show", "HEAD~1", cwd=root)
    assert "one line more" in git("show", "HEAD~1", cwd=root)
    assert git("status", "--porcelain", cwd=root) == ""
    before = commits(files_client, library)
    assert listed(files_client, library)["next_offset"] is None
    assert read(files_client, library, sha256(FIRST))["line_count"] == 3
    assert commits(files_client, library) == before  # the reads committed nothing


# ---- a raw file that cannot be read -------------------------------------------------------------

BROKEN = b"extra:\n  a: b\n"  # a field whose value is a mapping: frontmatter.load reads none of it


def broken_raw(client, library, source):
    """Make the raw file of ``source`` unreadable, the way a hand that edits it half does."""
    path = where(client, library) / source["path"]
    opening, rest = path.read_bytes().split(b"\n---\n\n", 1)
    path.write_bytes(opening + b"\n" + BROKEN + b"---\n\n" + rest)


def test_a_raw_file_that_cannot_be_read_costs_its_own_place_in_the_list(files_client):
    library = made(files_client)
    good = ingested(files_client, library["id"], "rules.md", FIRST)
    torn = ingested(files_client, library["id"], "torn.md", SECOND)
    broken_raw(files_client, library, torn)
    page = listed(files_client, library)
    assert [item["id"] for item in page["items"]] == [good["id"]]
    assert page["warnings"] == [torn["path"]]
    assert read(files_client, library, good["id"]) == good
    body = problem(
        files_client.get(SOURCE.format(library_id=library["id"], source_id=torn["id"])),
        422,
        "invalid-source-file",
    )
    assert body["detail"] == f"invalid-source-file: {torn['path']}"


def test_a_listing_without_a_file_that_cannot_be_read_says_no_warnings(files_client):
    library = made(files_client)
    ingested(files_client, library["id"], "rules.md", FIRST)
    assert "warnings" not in listed(files_client, library)


def mistyped_status(client, library, source, written="Current"):
    """Write a ``lore_status`` the three values are not, the way a hand in an editor does."""
    path = where(client, library) / source["path"]
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('lore_status: "current"', f'lore_status: "{written}"'), encoding="utf-8")


def test_a_mistyped_lore_status_is_said_in_the_warnings(files_client):
    library = made(files_client)
    good = ingested(files_client, library["id"], "rules.md", FIRST)
    typed = ingested(files_client, library["id"], "typed.md", SECOND)
    mistyped_status(files_client, library, typed)
    page = listed(files_client, library)
    assert [item["id"] for item in page["items"]] == [good["id"]]
    warning = page["warnings"]
    assert len(warning) == 1
    assert typed["path"] in warning[0]
    assert "Current" in warning[0]
    assert all(value in warning[0] for value in ("current", "expired", "superseded"))
    assert read(files_client, library, good["id"]) == good


# ---- what is asked of an upload -----------------------------------------------------------------


def test_an_upload_of_another_extension_or_media_is_refused(files_client):
    library = made(files_client)
    problem(upload(files_client, library["id"], "notes.txt", FIRST), 415, "unsupported-media-type")
    other_media = files_client.post(
        SOURCES.format(library_id=library["id"]),
        params={"filename": "rules.md"},
        content=FIRST,
        headers={"Content-Type": "text/plain"},
    )
    problem(other_media, 415, "unsupported-media-type")
    assert listed(files_client, library)["items"] == []


def test_a_body_that_is_too_large_is_refused(files_client):
    library = made(files_client)
    problem(upload(files_client, library["id"], "big.md", b"x" * (1048576 + 1)), 413, "source-too-large")
    assert listed(files_client, library)["items"] == []


@pytest.mark.parametrize(
    "data",
    [
        b"",  # empty
        b"\xff\xfe not utf-8",  # not UTF-8
        "\ufefffirst line\n".encode("utf-8"),  # a BOM
        b"first \0 line\n",  # a NUL
        b"\n\n",  # nothing that says anything
    ],
    ids=["empty", "not-utf-8", "bom", "nul", "blank"],
)
def test_a_body_that_is_no_text_is_invalid_input(files_client, data):
    library = made(files_client)
    problem(upload(files_client, library["id"], "rules.md", data), 422, "invalid-input")
    assert listed(files_client, library)["items"] == []


@pytest.mark.parametrize(
    "filename",
    ["", "a" * 256, "a/b.md", "a\\b.md", "a\nb.md", ".md", "..md"],
    ids=["empty", "long", "slash", "backslash", "control", "no-stem", "dot-stem"],
)
def test_a_name_that_cannot_name_an_upload_is_invalid_input(files_client, filename):
    library = made(files_client)
    problem(upload(files_client, library["id"], filename, FIRST), 422, "invalid-input")
    assert listed(files_client, library)["items"] == []


def test_a_second_filename_parameter_or_another_is_refused(files_client):
    library = made(files_client)
    problem(
        files_client.post(
            SOURCES.format(library_id=library["id"]),
            params=[("filename", "rules.md"), ("filename", "other.md")],
            content=FIRST,
            headers=OCTET_STREAM,
        ),
        422,
        "invalid-input",
    )
    problem(
        files_client.post(
            SOURCES.format(library_id=library["id"]),
            params={"filename": "rules.md", "type": "papers"},
            content=FIRST,
            headers=OCTET_STREAM,
        ),
        422,
        "invalid-input",
    )


def test_a_body_encoded_or_declared_beyond_the_cap_is_refused_before_it_arrives(files_client):
    """The receipt of the body asks what ``postgres`` asks of it: encoded another way than
    identity is 415, a declared length beyond the cap 413, both before a byte is read."""
    library = made(files_client)
    gzip = files_client.post(
        SOURCES.format(library_id=library["id"]),
        params={"filename": "rules.md"},
        content=FIRST,
        headers={**OCTET_STREAM, "Content-Encoding": "gzip"},
    )
    problem(gzip, 415, "unsupported-media-type")
    declared = files_client.post(
        SOURCES.format(library_id=library["id"]),
        params={"filename": "big.md"},
        content=b"x",
        headers={**OCTET_STREAM, "Content-Length": str(1048576 + 1)},
    )
    problem(declared, 413, "source-too-large")
    assert listed(files_client, library)["items"] == []


def test_a_body_that_stops_arriving_is_answered_a_timeout(files_client, monkeypatch):
    """A body that does not arrive within the deadline is answered 408 and nothing is stored."""
    from lore_library import files_api

    library = made(files_client)
    monkeypatch.setattr(files_api, "UPLOAD_DEADLINE", 0.5, raising=False)

    def slow_body():
        yield b"first"
        time.sleep(2.0)
        yield b"second"

    problem(
        files_client.post(
            SOURCES.format(library_id=library["id"]),
            params={"filename": "slow.md"},
            content=slow_body(),
            headers=OCTET_STREAM,
        ),
        408,
        "upload-timeout",
    )
    assert listed(files_client, library)["items"] == []


# ---- a library that is archived -----------------------------------------------------------------


def test_an_archived_library_is_a_conflict_to_every_route_of_the_sources(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "rules.md", FIRST)
    response = files_client.post(COLLECTION + f"/{library['id']}/archive", headers={"If-Match": '"2"'})
    assert response.status_code == 200, response.text
    problem(upload(files_client, library["id"], "other.md", SECOND), 409, "library-archived")
    problem(files_client.get(SOURCES.format(library_id=library["id"])), 409, "library-archived")
    problem(
        files_client.get(SOURCE.format(library_id=library["id"], source_id=source["id"])),
        409,
        "library-archived",
    )
    problem(
        files_client.patch(
            COLLECTION + f"/{library['id']}", json={"title": "New"}, headers={"If-Match": '"3"'}
        ),
        409,
        "library-archived",
    )
    assert files_client.get(COLLECTION).json()["items"] == []  # archived: not listed by default
    archived = files_client.get(COLLECTION, params={"status": "archived"}).json()["items"]
    assert [found["id"] for found in archived] == [library["id"]]
    assert len(files_client.get(COLLECTION, params={"status": "all"}).json()["items"]) == 1
    restored = files_client.post(COLLECTION + f"/{library['id']}/restore", headers={"If-Match": '"3"'})
    assert restored.status_code == 200, restored.text
    assert read(files_client, library, source["id"]) == source


def test_a_library_that_is_not_registered_is_not_found(files_client):
    problem(files_client.get(SOURCES.format(library_id=NOBODY)), 404, "library-not-found")
    problem(upload(files_client, NOBODY, "rules.md", FIRST), 404, "library-not-found")
    problem(
        files_client.get(SOURCE.format(library_id=NOBODY, source_id=sha256(FIRST))),
        404,
        "library-not-found",
    )


# ---- two uploads at once ------------------------------------------------------------------------


def test_two_uploads_at_once_are_two_commits_of_their_own(files_client):
    """The writes of one library queue up behind the one object the service holds: both uploads
    succeed, neither is a 503, and each commit carries its own file alone."""
    library = made(files_client)
    answers, threads = [], []
    work = [("rules.md", FIRST), ("table.csv", SECOND)]

    def send(name, data):
        answers.append(upload(files_client, library["id"], name, data))

    for name, data in work:
        thread = threading.Thread(target=send, args=(name, data))
        threads.append(thread)
        thread.start()
    for thread in threads:
        thread.join()
    assert [answer.status_code for answer in answers] == [201, 201], [answer.text for answer in answers]
    held = files_client.app.state.libraries.get(library["id"])
    assert held.revision() == 3
    story = ingest_commits(files_client, library)
    assert set(story) == {"ingest: rules.md", "ingest: table.csv"}, commits(files_client, library)
    for paths in story.values():
        assert len(paths) == 1  # each commit carries its own raw file, and nothing of the other
    assert listed(files_client, library)["next_offset"] is None
    assert git("status", "--porcelain", cwd=where(files_client, library)) == ""


# ---- what the summary holds, and what an upload may not cover (LL-186-2, LL-186-6) ---------


def test_an_upload_with_control_characters_is_listed_and_read(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "Rules.md", b"\x1b[31mred\nbody\n")
    assert listed(files_client, library) == {"items": [source], "next_offset": None}  # not a warning
    assert read(files_client, library, source["id"]) == source


def test_an_upload_does_not_cover_a_raw_file_that_cannot_be_read(files_client):
    library = made(files_client)
    kept = ingested(files_client, library["id"], "Anchor.md", FIRST)
    day = kept["path"].rsplit("/", 1)[-1][:10]  # the day of the uploads, the first of the name
    broken = where(files_client, library) / "raw" / "articles" / f"{day}-x.md"
    broken.write_bytes(b"---\ntitle: [\n---\n\nbroken\n")  # a front matter no one can read
    second = ingested(files_client, library["id"], "x.md", b"a body of its own\n")
    assert second["path"].endswith("-x-2.md")  # not the name of the broken file
    assert broken.read_bytes() == b"---\ntitle: [\n---\n\nbroken\n"  # not one byte of it


# ---- uploads that carry validity: LL-197 ----------------------------------------------------


def front_of(client, library, source):
    """The front matter and the body of the raw file of one source, as they are stored."""
    raw = (where(client, library) / source["path"]).read_bytes()
    opening, body = raw.split(b"\n---\n\n", 1)
    return opening.decode("utf-8"), body


def test_an_upload_that_carries_validity_writes_it_in_the_front_matter(files_client):
    library = made(files_client)
    response = upload(
        files_client,
        library["id"],
        "Rules.md",
        FIRST,
        valid_from="2026-01-01",
        valid_until="2026-12-31",
        reason="年度准则，年底换版",
    )
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["valid_from"] == "2026-01-01"
    assert source["valid_until"] == "2026-12-31"
    assert source["reason"] == "年度准则，年底换版"
    head, body = front_of(files_client, library, source)
    assert 'lore_valid_from: "2026-01-01"' in head
    assert 'lore_valid_until: "2026-12-31"' in head
    assert 'lore_reason: "年度准则，年底换版"' in head
    assert body == FIRST  # the body of the upload is there as it was


def test_an_upload_without_validity_writes_no_lore_validity_fields(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "Rules.md", FIRST)
    head, _ = front_of(files_client, library, source)
    assert "lore_valid_from" not in head
    assert "lore_valid_until" not in head
    assert "lore_reason" not in head
    assert 'lore_status: "current"' in head  # the status line stays as it always was


def test_the_same_bytes_again_with_validity_write_nothing(files_client):
    library = made(files_client)
    first = ingested(files_client, library["id"], "Rules.md", FIRST)
    response = upload(files_client, library["id"], "Rules.md", FIRST, valid_until="2026-12-31")
    assert response.status_code == 200, response.text
    assert response.json() == first
    head, _ = front_of(files_client, library, first)
    assert "lore_valid_until" not in head  # the second upload changed no front matter


def test_the_same_bytes_again_with_a_bad_validity_are_answered_200_all_the_same(files_client):
    """The bytes the library holds already are answered 200 without the validity being looked at:
    a second upload of them with a day that is not a day of the calendar is no 422, and no front
    matter is written."""
    library = made(files_client)
    first = ingested(files_client, library["id"], "Rules.md", FIRST)
    response = upload(files_client, library["id"], "Rules.md", FIRST, valid_until="2026-13-01")
    assert response.status_code == 200, response.text
    assert response.json() == first
    head, _ = front_of(files_client, library, first)
    assert "lore_valid_until" not in head


def test_a_patch_changes_what_the_upload_wrote(files_client):
    library = made(files_client)
    response = upload(files_client, library["id"], "Rules.md", FIRST, valid_until="2026-12-31")
    source = response.json()
    changed = files_client.patch(
        SOURCE.format(library_id=library["id"], source_id=source["id"]), json={"valid_until": "2027-06-30"}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["source"]["valid_until"] == "2027-06-30"
    head, _ = front_of(files_client, library, source)
    assert 'lore_valid_until: "2027-06-30"' in head


def test_a_bad_valid_until_is_refused_with_a_reason(files_client):
    library = made(files_client)
    for value in ("2026/12/31", "2026-13-01", "2026-02-30", "20261231"):
        body = problem(
            upload(files_client, library["id"], "Rules.md", FIRST, valid_until=value), 422, "invalid-input"
        )
        assert "valid_until" in body["detail"], body
        assert value in body["detail"], body
        assert "YYYY-MM-DD" in body["detail"], body


def test_a_valid_from_after_the_valid_until_is_refused(files_client):
    library = made(files_client)
    body = problem(
        upload(
            files_client,
            library["id"],
            "Rules.md",
            FIRST,
            valid_from="2027-01-01",
            valid_until="2026-12-31",
        ),
        422,
        "invalid-input",
    )
    assert "不能晚于" in body["detail"], body


def test_a_current_upload_that_is_already_past_is_refused(files_client, monkeypatch):
    import lore_library.files_api as files_api

    library = made(files_client)
    monkeypatch.setattr(files_api, "today", lambda: date(2026, 7, 15))
    body = problem(
        upload(files_client, library["id"], "Rules.md", FIRST, valid_until="2026-07-14"), 422, "invalid-input"
    )
    assert body["detail"] == CURRENT_PAST_DETAIL, body
    today = upload(files_client, library["id"], "Today.md", SECOND, valid_until="2026-07-15")
    assert today.status_code == 201, today.text  # the day itself is still within the validity


def test_an_upload_marked_expired_may_be_past(files_client, monkeypatch):
    import lore_library.files_api as files_api

    library = made(files_client)
    monkeypatch.setattr(files_api, "today", lambda: date(2026, 7, 15))
    response = upload(
        files_client, library["id"], "Rules.md", FIRST, status="expired", valid_until="2026-07-14"
    )
    assert response.status_code == 201, response.text
    head, _ = front_of(files_client, library, response.json())
    assert 'lore_status: "expired"' in head


def test_a_status_of_superseded_is_refused(files_client):
    library = made(files_client)
    body = problem(
        upload(files_client, library["id"], "Rules.md", FIRST, status="superseded"), 422, "invalid-input"
    )
    assert "被取代" in body["detail"], body


def test_a_status_the_upload_does_not_take_is_refused(files_client):
    library = made(files_client)
    body = problem(
        upload(files_client, library["id"], "Rules.md", FIRST, status="archived"), 422, "invalid-input"
    )
    assert "current" in body["detail"] and "expired" in body["detail"], body


def test_a_reason_of_501_characters_is_refused(files_client):
    library = made(files_client)
    body = problem(
        upload(files_client, library["id"], "Rules.md", FIRST, reason="长" * 501), 422, "invalid-input"
    )
    assert "reason" in body["detail"], body


def test_an_empty_reason_is_refused(files_client):
    library = made(files_client)
    body = problem(upload(files_client, library["id"], "Rules.md", FIRST, reason="  "), 422, "invalid-input")
    assert "reason" in body["detail"], body


# ---- the upload checks a network entry reuses before making a library (#456) ----------------


def tree(root):
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))


def test_the_upload_checks_accept_valid_input_without_persisting(files_client):
    """A network entry can check one upload with ``check_upload`` and ``check_validity`` before it
    makes a library; valid input still goes through the ordinary upload afterwards."""
    library = made(files_client)
    root = where(files_client, library)
    before = tree(root)
    check_upload("Rules.md", None, FIRST, files_client.app.state.settings.max_upload_bytes)
    assert check_validity("2026-01-01", None, None, "预检") == {
        "lore_valid_from": "2026-01-01",
        "lore_reason": "预检",
    }
    assert tree(root) == before
    assert listed(files_client, library)["items"] == []

    response = upload(files_client, library["id"], "Rules.md", FIRST, valid_from="2026-01-01", reason="预检")
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["valid_from"] == "2026-01-01"
    assert source["reason"] == "预检"


def test_the_upload_checks_take_the_shared_format_list(files_client):
    limit = files_client.app.state.settings.max_upload_bytes
    for filename, data in (
        ("rules.md", FIRST),
        ("table.csv", SECOND),
        ("events.jsonl", THIRD),
        ("report.pdf", b"%PDF-1.4\n"),
        ("page.html", b"<p>hello</p>\n"),
    ):
        check_upload(filename, None, data, limit)
    for filename in ("notes.txt", "document.docx"):
        with pytest.raises(Problem) as refused:
            check_upload(filename, None, FIRST, limit)
        assert (refused.value.status, refused.value.kind) == (415, "unsupported-media-type")


def test_the_upload_checks_refuse_what_the_upload_refuses_without_persisting(files_client):
    library = made(files_client)
    root = where(files_client, library)
    before = tree(root)
    limit = files_client.app.state.settings.max_upload_bytes
    cases = [
        ("", None, FIRST, 422, "invalid-input"),
        ("rules.md", None, b"", 422, "invalid-input"),
        ("big.md", None, b"x" * (MAX_BYTES + 1), 413, "source-too-large"),
        ("notes.txt", None, FIRST, 415, "unsupported-media-type"),
        ("report.pdf", "articles", b"%PDF-1.4\n", 422, "invalid-input"),
        ("rules.md", "papers", FIRST, 422, "invalid-input"),
        ("rules.md", None, b"\xff\xfe not utf-8", 422, "invalid-input"),
        ("rules.md", None, "\ufefffirst line\n".encode("utf-8"), 422, "invalid-input"),
        ("rules.md", None, b"first \0 line\n", 422, "invalid-input"),
        ("rules.md", None, b"\n\n", 422, "invalid-input"),
        ("report.pdf", None, b"not a pdf", 415, "unsupported-media-type"),
    ]
    for filename, kind, data, status, kind_error in cases:
        with pytest.raises(Problem) as refused:
            check_upload(filename, kind, data, limit)
        assert (refused.value.status, refused.value.kind) == (status, kind_error), filename
        parameters = {"type": kind} if kind is not None else {}
        problem(upload(files_client, library["id"], filename, data, **parameters), status, kind_error)
    with pytest.raises(Problem) as refused:
        check_upload("report.pdf", None, b"%PDF-1.4 extra", 10)
    assert (refused.value.status, refused.value.kind) == (413, "source-too-large")
    assert tree(root) == before
    assert listed(files_client, library)["items"] == []
    assert len(files_client.get(COLLECTION).json()["items"]) == 1
