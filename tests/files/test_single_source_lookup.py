"""Reading one source by its id without listing the library again (Issue #251).

The library is filled through the service with one synthetic set of sources. Each case counts the
full listings ``DiskLibrary.sources()`` makes and the raw source files opened, then checks the
same answer the route gives. A path table kept for one HEAD of one library is rebuilt when HEAD
changes, and a changed, moved, missing or broken file is never answered from an old value.
"""

import hashlib
from contextlib import contextmanager

import pytest

import lore_library.library_disk as library_disk
from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest
from lore_library import frontmatter
from lore_library.library_disk import DiskLibrary
from lore_library.library_git import LibraryError

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
CONTENT = SOURCE + "/content"
RESOLVE = SOURCES + "/resolve"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
MOST = 6


class Calls(dict):
    def __init__(self):
        super().__init__(sources=0, bodies=0)

    def reset(self):
        self["sources"] = self["bodies"] = 0


@contextmanager
def counted(monkeypatch):
    """Count calls of ``DiskLibrary.sources`` and opens of raw source files below ``raw/``."""
    calls = Calls()
    original_sources = DiskLibrary.sources
    original_load = library_disk._load

    def sources(self, *arguments, **options):
        calls["sources"] += 1
        return original_sources(self, *arguments, **options)

    def load(root, path):
        if path.startswith("raw/") and path.endswith(".md") and not path.endswith("/_index.md"):
            calls["bodies"] += 1
        return original_load(root, path)

    monkeypatch.setattr(DiskLibrary, "sources", sources)
    monkeypatch.setattr(library_disk, "_load", load)
    yield calls


def body_of(index):
    return f"source {index} first line\nsource {index} second line\n".encode()


def synthetic(client, count=MOST):
    """A library in the service with ``count`` uploaded text sources, and their records."""
    library = client.post(COLLECTION, json={"name": "synthetic"}).json()
    sources = []
    for index in range(count):
        response = client.post(
            SOURCES.format(library_id=library["id"]),
            params={"filename": f"Note{index}.md"},
            content=body_of(index),
            headers=OCTET_STREAM,
        )
        assert response.status_code == 201, response.text
        sources.append(response.json())
    return library, sources


def disk(client, library):
    return client.app.state.libraries.get(library["id"])


def raw_bytes(source_id, body, title="Note0", line_count=1):
    fields = {
        "title": title,
        "lore_filename": f"{title}.md",
        "lore_format": "md",
        "lore_sha256": source_id,
        "lore_body_sha256": source_id,
        "lore_line_count": line_count,
        "lore_status": "current",
    }
    return b"---\n" + frontmatter.dump(fields).encode("utf-8") + b"\n---\n\n" + body


# ---- the four cases: counts before and after the path table ------------------------------------


def test_first_lookup_builds_the_table_once_and_later_hits_read_one_record(files_client, monkeypatch):
    library, sources = synthetic(files_client)
    studio = disk(files_client, library)
    with counted(monkeypatch) as calls:
        first = studio.record(sources[0]["id"])
        # The first lookup lists the six files once and takes the wanted record from that listing.
        assert dict(calls) == {"sources": 1, "bodies": MOST}
        assert first["path"] == sources[0]["path"] and first["source_id"] == sources[0]["id"]
        calls.reset()
        assert studio.record(sources[0]["id"]) == first
        # A hit reads that one raw file and lists nothing.
        assert dict(calls) == {"sources": 0, "bodies": 1}


def test_consecutive_reads_by_id_reuse_the_table(files_client, monkeypatch):
    library, sources = synthetic(files_client)
    expected = {
        item["id"]: item
        for item in files_client.get(SOURCES.format(library_id=library["id"])).json()["items"]
    }
    disk(files_client, library).record(sources[0]["id"])  # build the table before counting
    with counted(monkeypatch) as calls:
        answers = []
        for source in sources:
            response = files_client.get(SOURCE.format(library_id=library["id"], source_id=source["id"]))
            assert response.status_code == 200, response.text
            answers.append(response.json())
    assert dict(calls) == {"sources": 0, "bodies": MOST}
    assert answers == [expected[source["id"]] for source in sources]


def test_resolving_many_references_reads_each_source_once(files_client, monkeypatch):
    library, sources = synthetic(files_client)
    disk(files_client, library).record(sources[0]["id"])  # build the table before counting
    with counted(monkeypatch) as calls:
        answers = []
        for source in sources:
            response = files_client.post(
                RESOLVE.format(library_id=library["id"]),
                json={"source_ref": {"source_id": source["id"], "start_line": 1, "end_line": 1}},
            )
            assert response.status_code == 200, response.text
            answers.append(response.json())
    assert dict(calls) == {"sources": 0, "bodies": MOST}
    for index, answer in enumerate(answers):
        assert answer["status"] == "resolved"
        assert answer["path"] == sources[index]["path"]
        assert answer["text"] == f"source {index} first line"


def test_one_version_operation_reuses_the_record(files_client, monkeypatch):
    library, sources = synthetic(files_client)
    studio = disk(files_client, library)
    studio.record(sources[0]["id"])  # build the table before counting
    before = studio.revision()
    with counted(monkeypatch) as calls:
        response = files_client.post(
            SOURCE.format(library_id=library["id"], source_id=sources[0]["id"]) + "/expire",
            json={"reason": "过期"},
        )
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["revision"] == before + 1
    assert answer["source"]["status"] == "expired" and answer["source"]["reason"] == "过期"
    # One read for the locked source; one listing in the relations rebuild; one backup and two
    # index passes of the six raw files while apply writes. No lookup lists the library again.
    assert dict(calls) == {"sources": 1, "bodies": 20}


# ---- the table belongs to one library and one HEAD ---------------------------------------------


def test_each_library_keeps_its_own_table(files_client):
    body = b"the same bytes in two libraries\n"
    first = files_client.post(COLLECTION, json={"name": "first"}).json()
    second = files_client.post(COLLECTION, json={"name": "second"}).json()
    first_source = files_client.post(
        SOURCES.format(library_id=first["id"]),
        params={"filename": "Rules.md"},
        content=body,
        headers=OCTET_STREAM,
    ).json()
    second_source = files_client.post(
        SOURCES.format(library_id=second["id"]),
        params={"filename": "Other.md"},
        content=body,
        headers=OCTET_STREAM,
    ).json()
    assert first_source["id"] == second_source["id"] == hashlib.sha256(body).hexdigest()
    assert first_source["path"] != second_source["path"]
    assert disk(files_client, first).record(first_source["id"])["path"] == first_source["path"]
    assert disk(files_client, second).record(second_source["id"])["path"] == second_source["path"]


def test_a_committed_change_rebuilds_the_table_for_the_new_head(files_client, monkeypatch):
    library, sources = synthetic(files_client, count=2)
    studio = disk(files_client, library)
    source = sources[0]
    studio.record(source["id"])  # build the table before changing the HEAD
    new_body = b"changed body\nsecond line\n"
    new_id = hashlib.sha256(new_body).hexdigest()
    studio.apply({source["path"]: raw_bytes(new_id, new_body, line_count=2)}, "update", "a new source id")
    with counted(monkeypatch) as calls:
        with pytest.raises(LibraryError) as raised:
            studio.record(source["id"])
        assert raised.value.reason == "source-not-found"
        assert str(raised.value) == f"source-not-found: {source['id']}"
        # The old id is not answered from the table of the old HEAD: it was listed again.
        assert calls["sources"] == 1
        calls.reset()
        record = studio.record(new_id)
        assert dict(calls) == {"sources": 0, "bodies": 1}
    assert record["path"] == source["path"] and record["source_id"] == new_id
    assert record["content_sha256"] == new_id


# ---- a changed, moved, missing or broken file never answers with an old value ------------------


def test_a_changed_body_is_read_not_the_old_value(files_client):
    library, sources = synthetic(files_client, count=2)
    studio = disk(files_client, library)
    source = sources[0]
    studio.record(source["id"])  # build the table
    path = studio.path / source["path"]
    path.write_bytes(path.read_bytes().replace(b"source 0 first line", b"source 0 changed line"))
    record = studio.record(source["id"])
    changed_body = b"source 0 changed line\nsource 0 second line\n"
    assert record["source_id"] == source["id"]  # lore_sha256 still names it
    assert record["content_sha256"] == hashlib.sha256(changed_body).hexdigest()
    assert record["line_count"] == 2
    assert studio.source(source["id"]) == changed_body


def test_an_uncommitted_new_id_does_not_resolve_the_old_id(files_client):
    library, sources = synthetic(files_client, count=2)
    studio = disk(files_client, library)
    source = sources[0]
    studio.record(source["id"])  # build the table
    new_body = b"a different body\n"
    new_id = hashlib.sha256(new_body).hexdigest()
    (studio.path / source["path"]).write_bytes(raw_bytes(new_id, new_body))
    with pytest.raises(LibraryError) as raised:
        studio.record(source["id"])
    assert raised.value.reason == "source-not-found"
    assert str(raised.value) == f"source-not-found: {source['id']}"
    record = studio.record(new_id)
    assert record["path"] == source["path"] and record["source_id"] == new_id


def test_a_moved_file_is_found_at_its_new_path_and_a_missing_one_is_not(files_client):
    library, sources = synthetic(files_client, count=2)
    studio = disk(files_client, library)
    source = sources[0]
    studio.record(source["id"])  # build the table
    old_path = studio.path / source["path"]
    new_path = f"{source['path'].rsplit('/', 1)[0]}/moved-note.md"
    old_path.rename(studio.path / new_path)
    moved = studio.record(source["id"])
    assert moved["path"] == new_path and moved["path"] != source["path"]
    assert studio.source(source["id"]) == body_of(0)
    (studio.path / new_path).unlink()
    for call in (
        studio.record,
        studio.source,
        lambda source_id: studio.lines(source_id, 1, 1),
    ):
        with pytest.raises(LibraryError) as raised:
            call(source["id"])
        assert raised.value.reason == "source-not-found"
        assert str(raised.value) == f"source-not-found: {source['id']}"


def test_a_corrupted_file_keeps_the_errors_of_a_full_listing(files_client):
    library, sources = synthetic(files_client, count=2)
    studio = disk(files_client, library)
    source = sources[0]
    studio.record(source["id"])  # build the table
    path = studio.path / source["path"]
    # The id is still named in the front matter, so the file is one that cannot be read.
    path.write_bytes(f"---\nlore_sha256: {source['id']}\ntitle: [broken\n---\n\nstill here\n".encode())
    with pytest.raises(LibraryError) as raised:
        studio.record(source["id"])
    assert raised.value.reason == "invalid-source-file"
    assert str(raised.value) == f"invalid-source-file: {source['path']}"
    # Not text at all: no id can be read from it, so no file is known by the id.
    path.write_bytes(b"\xff\xfe not text\n")
    with pytest.raises(LibraryError) as raised:
        studio.record(source["id"])
    assert raised.value.reason == "source-not-found"
    assert str(raised.value) == f"source-not-found: {source['id']}"


# ---- one broken source is left out of the library, the healthy ones are read ------------------


def test_a_list_id_is_isolated_with_a_diagnostic_and_the_other_source_still_reads(files_client):
    library, sources = synthetic(files_client, count=2)
    good, bad = sources
    path = disk(files_client, library).path / bad["path"]
    original = path.read_bytes()
    corrupted = original.replace(
        f'lore_sha256: "{bad["id"]}"'.encode(), f'lore_sha256: ["{bad["id"]}"]'.encode()
    )
    path.write_bytes(corrupted)

    detail = files_client.get(SOURCE.format(library_id=library["id"], source_id=good["id"]))
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == good["id"] and detail.json()["path"] == good["path"]
    content = files_client.get(CONTENT.format(library_id=library["id"], source_id=good["id"]))
    assert content.status_code == 200 and content.content == body_of(0)
    resolved = files_client.post(
        RESOLVE.format(library_id=library["id"]),
        json={"source_ref": {"source_id": good["id"], "start_line": 1, "end_line": 1}},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "resolved" and resolved.json()["text"] == "source 0 first line"

    listed = files_client.get(SOURCES.format(library_id=library["id"]))
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [good["id"]]
    assert listed.json()["warnings"] == [bad["path"]]
    broken = files_client.get(SOURCE.format(library_id=library["id"], source_id=bad["id"]))
    assert broken.status_code == 422, broken.text
    assert broken.json()["type"] == "urn:lorelibrary:problem:invalid-source-file"
    assert broken.json()["detail"] == f"invalid-source-file: {bad['path']}"

    path.write_bytes(original)
    repaired = files_client.get(SOURCE.format(library_id=library["id"], source_id=bad["id"]))
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["id"] == bad["id"]
    assert "warnings" not in files_client.get(SOURCES.format(library_id=library["id"])).json()
