"""Offline probe for issue #357: two synthetic libraries, same-named files and LightRAG mapping.

No LightRAG is imported, installed or called; no service is started on a port and no model or
network is used. The library side runs through the public ``files`` HTTP routes in-process, with
synthetic data only. The LightRAG ``POST /query/data`` payloads in this file are documentation
shaped test doubles, not captured LightRAG responses; real acceptance needs the pinned server.
"""

from __future__ import annotations

import copy
from datetime import date
from urllib.parse import quote

import pytest
from network import sample_data
from network.lightrag_mapping import (
    DocumentMap,
    build_manifest,
    check_query_data,
    map_file_path,
    unique_word_status,
)

from files.files_tools import service as files_service
from lore_library import files_api, frontmatter
from lore_library.files_relations import relations_bytes

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
CONTENT = SOURCE + "/content"
RESOLVE = SOURCES + "/resolve"
WIKI = COLLECTION + "/{library_id}/wiki"
ARTICLE = WIKI + "/{filename}"
RELATIONS = COLLECTION + "/{library_id}/relations"
HISTORY = COLLECTION + "/{library_id}/history"
HISTORY_REVISION = HISTORY + "/{revision}"
OCTET = {"Content-Type": "application/octet-stream"}
SAMPLE_DATE = date(2026, 12, 24)
WIKI_PATH = "wiki/topics/shared-topic.md"
WIKI_FILENAME = "shared-topic.md"
WIKI_TITLE = "同名条目的合成汇编"
GLOSSARY_SENTENCE = sample_data.GLOSSARY.splitlines()[2]


def created(client, key):
    meta = sample_data.LIBRARIES[key]
    response = client.post(
        COLLECTION,
        json={"name": meta["name"], "title": meta["title"], "description": meta["description"]},
    )
    assert response.status_code == 201, response.text
    return response.json()


def uploaded(client, library_id, filename, data):
    response = client.post(
        SOURCES.format(library_id=library_id),
        params={"filename": filename},
        content=data,
        headers=OCTET,
    )
    assert response.status_code == 201, response.text
    return response.json()


def article_text(key, source):
    """A hand-written Wiki article for the offline fixture; not output of a model compile."""
    meta = sample_data.LIBRARIES[key]
    first, second = meta["unique_words"]
    raw_path = source["path"]
    quote_line = sample_data.SAMPLE_FILES[key]["shared-notes.md"].splitlines()[2]
    fields = {
        "title": WIKI_TITLE,
        "category": "topic",
        "sources": [raw_path],
        "summary": "合成样例：同名专题在两座库里各自引用自己的来源。",
        "tags": ["synthetic-357"],
        "updated": SAMPLE_DATE.isoformat(),
        "lore_relations": [
            {
                "subject": first,
                "subject_type": "synthetic-token",
                "verb": "appears-in",
                "object": "shared-notes",
                "object_type": "document",
                "evidence": "k1",
            }
        ],
    }
    body = (
        f"# {WIKI_TITLE}\n\n"
        f"{first} 与 {second} 只在{meta['title']}的这份汇编里引用。[^k1]\n\n"
        "## Sources\n\n"
        f"- [同名记录](../../{raw_path})\n"
    )
    definition = f'[^k1]: "{quote_line}" — [同名记录](../../{raw_path}#L3)'
    return f"---\n{frontmatter.dump(fields)}\n---\n\n{body}\n{definition}\n"


@pytest.fixture
def probe(monkeypatch, tmp_path):
    """Two libraries with the sample uploads and one hand-written committed article each."""
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    with files_service(monkeypatch, tmp_path) as client:
        state = {"client": client, "libraries": {}, "sources": {}, "sample_bytes": {}}
        for key in sample_data.LIBRARY_ORDER:
            library = created(client, key)
            state["libraries"][key] = library
            state["sources"][key] = {}
            state["sample_bytes"][key] = {}
            for filename in sorted(sample_data.SAMPLE_FILES[key]):
                data = sample_data.sample_path(key, filename).read_bytes()
                state["sample_bytes"][key][filename] = data
                state["sources"][key][filename] = uploaded(client, library["id"], filename, data)
        for key in sample_data.LIBRARY_ORDER:
            library_id = state["libraries"][key]["id"]
            library = client.app.state.libraries.get(library_id)
            source = state["sources"][key]["shared-notes.md"]
            changes = {WIKI_PATH: article_text(key, source).encode("utf-8")}
            rows = relations_bytes(library, changes)
            assert rows is not None
            changes["lore/relations.jsonl"] = rows
            library.apply(changes, "compile", "fixture: shared-topic")
        yield state


def raw_lines(key):
    return sample_data.SAMPLE_FILES[key]["shared-notes.md"].splitlines()


def test_samples_are_deterministic_small_and_distinct(tmp_path):
    written = sample_data.write_samples(tmp_path / "generated")
    for key in sample_data.LIBRARY_ORDER:
        for filename, expected in sample_data.SAMPLE_FILES[key].items():
            checked_in = sample_data.sample_path(key, filename).read_bytes()
            assert written[key][filename].read_bytes() == checked_in
            assert checked_in.decode("utf-8") == expected
    notes_a = sample_data.SAMPLE_FILES["a"]["shared-notes.md"]
    notes_b = sample_data.SAMPLE_FILES["b"]["shared-notes.md"]
    glossary_a = sample_data.SAMPLE_FILES["a"]["common-glossary.md"]
    glossary_b = sample_data.SAMPLE_FILES["b"]["common-glossary.md"]
    assert notes_a.splitlines()[0] == notes_b.splitlines()[0] == "# 同名记录"
    assert glossary_a == glossary_b == sample_data.GLOSSARY
    for word in sample_data.LIBRARIES["a"]["unique_words"]:
        assert word in notes_a and word not in notes_b and word not in glossary_a
    for word in sample_data.LIBRARIES["b"]["unique_words"]:
        assert word in notes_b and word not in notes_a and word not in glossary_b


def test_same_named_sources_stay_in_their_library(probe):
    client = probe["client"]
    library_a = probe["libraries"]["a"]
    library_b = probe["libraries"]["b"]
    notes_a = probe["sources"]["a"]["shared-notes.md"]
    notes_b = probe["sources"]["b"]["shared-notes.md"]
    glossary_a = probe["sources"]["a"]["common-glossary.md"]
    glossary_b = probe["sources"]["b"]["common-glossary.md"]

    assert notes_a["filename"] == notes_b["filename"] == "shared-notes.md"
    assert notes_a["path"] == notes_b["path"] == "raw/articles/2026-12-24-shared-notes.md"
    assert notes_a["id"] != notes_b["id"]
    assert notes_a["library_id"] == library_a["id"]
    assert notes_b["library_id"] == library_b["id"]
    # The byte-identical glossary collides in both path and source id: only library_id separates it.
    assert glossary_a["path"] == glossary_b["path"]
    assert glossary_a["id"] == glossary_b["id"]
    assert glossary_a["library_id"] == library_a["id"] != glossary_b["library_id"]

    for key, own in (("a", notes_a), ("b", notes_b)):
        lines_response = client.get(
            CONTENT.format(library_id=probe["libraries"][key]["id"], source_id=own["id"]),
            params={"start_line": 1, "end_line": 4},
        )
        assert lines_response.status_code == 200, lines_response.text
        answer = lines_response.json()
        assert answer["source_id"] == own["id"]
        assert answer["path"] == own["path"]
        assert answer["content_sha256"] == own["sha256"]
        assert answer["lines"][2] == {"line": 3, "file_line": 18, "page": None, "text": raw_lines(key)[2]}
        assert answer["lines"][3] == {"line": 4, "file_line": 19, "page": None, "text": raw_lines(key)[3]}
        read_text = "\n".join(line["text"] for line in answer["lines"])
        assert all(word in read_text for word in sample_data.LIBRARIES[key]["unique_words"])
        other_words = sample_data.LIBRARIES["b" if key == "a" else "a"]["unique_words"]
        assert all(word not in read_text for word in other_words)
        original = client.get(CONTENT.format(library_id=probe["libraries"][key]["id"], source_id=own["id"]))
        assert original.status_code == 200
        assert original.content == probe["sample_bytes"][key]["shared-notes.md"]

    foreign = client.get(
        SOURCE.format(library_id=library_b["id"], source_id=notes_a["id"]),
    )
    assert foreign.status_code == 404
    assert foreign.json()["type"] == "urn:lorelibrary:problem:source-not-found"

    for key, glossary in (("a", glossary_a), ("b", glossary_b)):
        via = client.get(SOURCE.format(library_id=probe["libraries"][key]["id"], source_id=glossary["id"]))
        assert via.status_code == 200
        assert via.json()["library_id"] == probe["libraries"][key]["id"]
        assert via.json()["id"] == glossary["id"]

    ref = {
        "source_id": notes_a["id"],
        "start_line": 3,
        "end_line": 3,
        "version": notes_a["version"],
        "content_sha256": notes_a["sha256"],
    }
    resolved = client.post(RESOLVE.format(library_id=library_a["id"]), json={"source_ref": ref}).json()
    assert resolved["status"] == "resolved"
    assert resolved["library_id"] == library_a["id"]
    assert resolved["source_id"] == notes_a["id"]
    assert resolved["path"] == notes_a["path"]
    assert resolved["text"] == raw_lines("a")[2]
    assert resolved["content_hash_verified"] is True
    assert resolved["line_count"] == 4
    current_revision = client.get(COLLECTION + f"/{library_a['id']}").json()["revision"]
    assert resolved["version"] == current_revision  # resolve reports the library revision now

    refused = client.post(RESOLVE.format(library_id=library_b["id"]), json={"source_ref": ref}).json()
    assert refused == {
        "status": "failed",
        "content_hash_verified": False,
        "library_id": library_b["id"],
        "error": "source_not_found",
        "message": "no source of this library matches the reference",
    }
    ref_b = {**ref, "source_id": notes_b["id"], "content_sha256": notes_b["sha256"]}
    resolved_b = client.post(RESOLVE.format(library_id=library_b["id"]), json={"source_ref": ref_b}).json()
    assert resolved_b["status"] == "resolved"
    assert resolved_b["text"] == raw_lines("b")[2]

    history = client.get(HISTORY.format(library_id=library_a["id"]), params={"path": notes_a["path"]}).json()
    ingest = [entry for entry in history["commits"] if entry["operation"] == "ingest"]
    assert len(ingest) == 1 and ingest[0]["revision"] == notes_a["version"]
    revision = client.get(
        HISTORY_REVISION.format(library_id=library_a["id"], revision=str(notes_a["version"])),
        params={"path": notes_a["path"]},
    ).json()
    assert revision["path"] == notes_a["path"]
    assert f'lore_sha256: "{notes_a["id"]}"' in revision["content"]


def test_wiki_relations_and_citations_bind_back_to_the_right_source(probe):
    client = probe["client"]
    relations_by_key = {}
    for key in sample_data.LIBRARY_ORDER:
        library = probe["libraries"][key]
        source = probe["sources"][key]["shared-notes.md"]
        own_words = sample_data.LIBRARIES[key]["unique_words"]
        other_words = sample_data.LIBRARIES["b" if key == "a" else "a"]["unique_words"]

        listed = client.get(WIKI.format(library_id=library["id"])).json()
        assert [item["path"] for item in listed["items"]] == [WIKI_PATH]
        assert listed["items"][0]["title"] == WIKI_TITLE
        assert listed["items"][0]["sources"] == [source["path"]]

        article = client.get(
            ARTICLE.format(library_id=library["id"], filename=WIKI_FILENAME),
        ).json()
        assert article["path"] == WIKI_PATH
        assert article["slug"] == "shared-topic"
        assert len(article["checks"]) == 1
        check = article["checks"][0]
        assert check["ok"] is True and check["code"] is None
        assert check["key"] == "k1"
        assert check["path"] == source["path"]
        assert check["start_line"] == check["end_line"] == 3
        assert check["quote"] == raw_lines(key)[2]
        assert article["lore_relations"][0]["subject"] == own_words[0]
        assert all(word in article["text"] for word in own_words)
        assert all(word not in article["text"] for word in other_words)

        relations = client.get(RELATIONS.format(library_id=library["id"])).json()["relations"]
        relations_by_key[key] = relations
        cited = next(row for row in relations if row["kind"] == "article-cites-source")
        assert cited == {
            "kind": "article-cites-source",
            "article": WIKI_PATH,
            "n": 0,
            "path": source["path"],
            "source_id": source["id"],
            "source_status": "current",
        }
        concept = next(row for row in relations if row["kind"] == "concept-relation")
        assert concept["article"] == WIKI_PATH
        assert concept["subject"] == own_words[0]
        assert concept["evidence"] == [
            {
                "key": "k1",
                "path": source["path"],
                "start_line": 3,
                "end_line": 3,
                "quote": raw_lines(key)[2],
                "source_id": source["id"],
                "source_status": "current",
            }
        ]
    a_cited = next(row for row in relations_by_key["a"] if row["kind"] == "article-cites-source")
    b_cited = next(row for row in relations_by_key["b"] if row["kind"] == "article-cites-source")
    assert a_cited["article"] == b_cited["article"] == WIKI_PATH
    assert a_cited["path"] == b_cited["path"]
    assert a_cited["source_id"] != b_cited["source_id"]


def document_manifest(state):
    documents = []
    for key in sample_data.LIBRARY_ORDER:
        library = state["libraries"][key]
        for source in state["sources"][key].values():
            documents.append(
                DocumentMap(
                    library_id=library["id"],
                    library_name=library["name"],
                    kind="raw",
                    document_path=source["path"],
                    filename=source["filename"],
                    source_id=source["id"],
                    version=source["version"],
                    content_sha256=source["sha256"],
                    line_count=source["line_count"],
                )
            )
        documents.append(
            DocumentMap(
                library_id=library["id"],
                library_name=library["name"],
                kind="wiki",
                document_path=WIKI_PATH,
                filename=WIKI_FILENAME,
            )
        )
    return build_manifest(documents)


def read_document(state, mapping):
    client = state["client"]
    if mapping["kind"] == "raw":
        response = client.get(
            CONTENT.format(library_id=mapping["library_id"], source_id=mapping["source_id"]),
        )
        assert response.status_code == 200, response.text
        return response.content.decode("utf-8")
    if mapping["kind"] == "wiki":
        response = client.get(
            ARTICLE.format(library_id=mapping["library_id"], filename=quote(mapping["filename"])),
        )
        assert response.status_code == 200, response.text
        return response.json()["text"]
    raise AssertionError(f"unknown document kind {mapping['kind']}")


def query_payload(state, key):
    """Test-double shaped like the expected LightRAG POST /query/data answer; not a real capture."""
    source = state["sources"][key]["shared-notes.md"]
    glossary = state["sources"][key]["common-glossary.md"]
    lines = raw_lines(key)
    first, second = sample_data.LIBRARIES[key]["unique_words"]
    return {
        "status": "success",
        "message": "Query processed successfully",
        "data": {
            "entities": [
                {
                    "entity_name": first,
                    "entity_type": "SYNTHETIC_TOKEN",
                    "description": f"{first} 出现在同名记录中。",
                    "source_id": "chunk-notes-1",
                }
            ],
            "relationships": [
                {
                    "src_id": first,
                    "tgt_id": "shared-notes",
                    "description": f"{first} 与 {second} 属于同一份记录。",
                    "keywords": f"{first}, {second}",
                    "weight": 1.0,
                    "source_id": "chunk-notes-1",
                    "file_path": source["path"],
                }
            ],
            "chunks": [
                {
                    "chunk_id": "chunk-notes-1",
                    "content": lines[2],
                    "file_path": source["path"],
                    "chunk_index": 1,
                    "tokens": 12,
                },
                {
                    "chunk_id": "chunk-notes-2",
                    "content": lines[3],
                    "file_path": source["path"],
                    "chunk_index": 2,
                    "tokens": 12,
                },
                {
                    "chunk_id": "chunk-glossary",
                    "content": GLOSSARY_SENTENCE,
                    "file_path": glossary["path"],
                    "chunk_index": 1,
                    "tokens": 18,
                },
            ],
            "references": [
                {"reference_id": "1", "file_path": source["path"], "content": lines[2]},
            ],
        },
        "metadata": {
            "query_mode": "local",
            "keywords": {"high_level": [], "low_level": [first]},
            "processing_time": 0.012,
            "total_results": 3,
        },
    }


def test_query_data_mapping_readback_and_unique_words_are_scoped(probe):
    manifest = document_manifest(probe)
    reports = {}
    for key in sample_data.LIBRARY_ORDER:
        library = probe["libraries"][key]
        source = probe["sources"][key]["shared-notes.md"]
        glossary = probe["sources"][key]["common-glossary.md"]
        report = check_query_data(
            query_payload(probe, key),
            manifest,
            library_id=library["id"],
            read_document=lambda mapping: read_document(probe, mapping),
        )
        reports[key] = report
        assert report["status"] == "mapped", report
        assert report["unmapped_count"] == 0
        assert report["missing_sections"] == []
        assert report["readback"]["status"] == "verified", report["readback"]
        mapped = {
            (document["library_id"], document["source_id"], document["document_path"])
            for document in report["mapped_documents"]
        }
        assert (library["id"], source["id"], source["path"]) in mapped
        assert (library["id"], glossary["id"], glossary["path"]) in mapped
        assert all(document["library_id"] == library["id"] for document in report["mapped_documents"])

    expected = {}
    for key in sample_data.LIBRARY_ORDER:
        library = probe["libraries"][key]
        source = probe["sources"][key]["shared-notes.md"]
        for word in sample_data.LIBRARIES[key]["unique_words"]:
            expected[word] = {"library_id": library["id"], "document_path": source["path"]}
    for key, other in (("a", "b"), ("b", "a")):
        statuses = unique_word_status(reports[key], expected)
        for word in sample_data.LIBRARIES[key]["unique_words"]:
            assert statuses[word]["status"] == "only_correct", statuses[word]
        for word in sample_data.LIBRARIES[other]["unique_words"]:
            assert statuses[word]["status"] == "not_returned", statuses[word]

    shared_path = probe["sources"]["a"]["shared-notes.md"]["path"]
    unscoped = map_file_path(shared_path, manifest)
    assert unscoped["status"] == "ambiguous_mapping"
    assert len(unscoped["candidates"]) == 2
    for key in sample_data.LIBRARY_ORDER:
        library = probe["libraries"][key]
        mapped = map_file_path(shared_path, manifest, library_id=library["id"])
        assert mapped["status"] == "mapped"
        assert mapped["source_id"] == probe["sources"][key]["shared-notes.md"]["id"]
        glossary_path = probe["sources"][key]["common-glossary.md"]["path"]
        glossary = map_file_path(glossary_path, manifest, library_id=library["id"])
        assert glossary["library_id"] == library["id"]
        assert glossary["source_id"] == probe["sources"][key]["common-glossary.md"]["id"]


def test_missing_and_ambiguous_mappings_are_reported_not_guessed(probe):
    manifest = document_manifest(probe)
    library_a = probe["libraries"]["a"]["id"]
    payload = query_payload(probe, "a")

    ambiguous = check_query_data(payload, manifest, library_id=None)
    assert ambiguous["status"] == "cannot_verify"
    assert ambiguous["unmapped_count"] == len(ambiguous["items"])
    assert all(item["mapping"]["status"] == "ambiguous_mapping" for item in ambiguous["items"])

    basename = copy.deepcopy(payload)
    basename["data"]["chunks"][0]["file_path"] = "shared-notes.md"
    report = check_query_data(basename, manifest, library_id=library_a)
    assert report["status"] == "cannot_verify"
    assert report["items"][0]["mapping"]["status"] == "unknown_mapping"
    assert "import manifest" in report["items"][0]["mapping"]["reason"]

    missing = copy.deepcopy(payload)
    for field in ("file_path", "source_id"):
        missing["data"]["chunks"][0].pop(field, None)
    report = check_query_data(missing, manifest, library_id=library_a)
    assert report["status"] == "cannot_verify"
    assert report["items"][0]["mapping"]["status"] == "missing_mapping"
    assert "no file_path" in report["items"][0]["mapping"]["reason"]

    tampered = copy.deepcopy(payload)
    lines_b = raw_lines("b")
    tampered["data"]["chunks"][0]["content"] = lines_b[2]
    tampered["data"]["chunks"][1]["content"] = lines_b[3]
    tampered["data"]["references"][0]["content"] = lines_b[2]
    report = check_query_data(
        tampered,
        manifest,
        library_id=library_a,
        read_document=lambda mapping: read_document(probe, mapping),
    )
    assert report["status"] == "cannot_verify"
    assert report["readback"]["status"] == "cannot_verify"
    assert "content_mismatch" in {item["status"] for item in report["readback"]["items"]}
    expected_b = {
        word: {
            "library_id": probe["libraries"]["b"]["id"],
            "document_path": probe["sources"]["b"]["shared-notes.md"]["path"],
        }
        for word in sample_data.LIBRARIES["b"]["unique_words"]
    }
    statuses = unique_word_status(report, expected_b)
    assert all(entry["status"] == "wrong_source" for entry in statuses.values())
