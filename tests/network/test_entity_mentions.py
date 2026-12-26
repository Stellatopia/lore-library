"""Build-only mention locations. Real temporary file libraries, fixed membership, no engine."""

from datetime import date
from hashlib import sha256
from unittest.mock import Mock

import pytest

from lore_library import frontmatter
from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError

NET = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
PATH = "wiki/topics/apples.md"
FIRST = "苹果生长在北边果园"
SECOND = "苹果公开了年度财报"
LINE = f"{FIRST}，{SECOND}。"
BODY = f"合成记录\n{LINE}\n"


@pytest.fixture
def build(tmp_path):
    libs = {}
    for key in ("east", "west"):
        lib = DiskLibrary.create(tmp_path / key, name=key)
        libs[key] = lib
        path, data = raw_file("notes.md", BODY.encode(), ingested=date(2026, 1, 1))
        lib.apply({path: data}, "upload", "synthetic source")
    service = NetworkIndexService(None, libs, Mock())
    service.network = Mock()
    service.network.list_libraries.return_value = [{"network_id": NET, "library_id": key} for key in libs]
    service.network.list_mappings.return_value = [
        {
            "network_id": NET,
            "library_id": key,
            "source_id": row["source_id"],
            "path": row["path"],
            "content_sha256": row["content_sha256"],
            "version": lib.source_versions()[row["path"]],
            "status": "approved",
        }
        for key, lib in libs.items()
        for row in lib.sources()
    ]
    try:
        yield service
    finally:
        for lib in libs.values():
            lib.close()
        assert not service.lightrag.mock_calls


def test_raw_before_wiki_preserves_each_occurrence_across_libraries(build):
    before = [lib.git.head() for lib in build.libraries.values()]
    mentions, relations = build._prepare_mentions(NET, "苹果")
    assert not relations
    assert [(m["library_id"], m["line"], m["column"] - 1, m["end_column"] - 1) for m in mentions] == [
        ("east", 2, 0, 2),
        ("east", 2, len(FIRST) + 1, len(FIRST) + 3),
        ("west", 2, 0, 2),
        ("west", 2, len(FIRST) + 1, len(FIRST) + 3),
    ]
    for m in mentions:
        lib = build.libraries[m["library_id"]]
        (row,) = lib.sources()
        assert m["network_id"] == NET
        assert (m["source_id"], m["path"]) == (row["source_id"], row["path"])
        assert m["version"] == lib.source_versions()[row["path"]]
        assert m["content_sha256"] == sha256(BODY.encode()).hexdigest()
        assert m["context"] == LINE
        assert m["context"][m["context_offset"] : m["context_offset"] + len(m["name"])] == "苹果"
    assert build._prepare_mentions(NET, "苹果") == (mentions, relations)
    assert before == [lib.git.head() for lib in build.libraries.values()]
    build.network.list_mappings.assert_called_with(NET, status="approved")


def wiki(lib, quotes, relations, **extra):
    (source,) = lib.sources()
    path = source["path"]
    fields = {"title": "合成记录", "sources": [path], "lore_relations": relations, **extra}
    markers = "".join(f"[^{key}]" for key in quotes)
    notes = "".join(f'[^{key}]: "{quote}" — [记录](../../{path}#L2)\n' for key, quote in quotes.items())
    text = (
        f"---\n{frontmatter.dump(fields)}\n---\n\n# 记录\n\n记录{markers}\n\n"
        f"## Sources\n\n- [记录](../../{path})\n{notes}"
    )
    lib.apply({PATH: text.encode()}, "compile", "synthetic article")
    return sha256(text.encode()).hexdigest()


FRUIT = {
    "subject": "苹果",
    "subject_type": "fruit",
    "verb": "grows-in",
    "object": "果园",
    "object_type": "place",
    "evidence": "k1",
}
COMPANY = {
    "subject": "财报",
    "subject_type": "report",
    "verb": "published-by",
    "object": "苹果",
    "object_type": "company",
    "evidence": "k2",
}


def test_each_role_maps_to_its_own_verified_quote_and_article_revision(build):
    lib = build.libraries["east"]
    digest = wiki(lib, {"k1": FIRST, "k2": SECOND}, [FRUIT, COMPANY])
    before = lib.git.head()
    hits, (fruit, company) = build._prepare_mentions(NET, "苹果")
    assert (fruit["position"], company["position"]) == (0, 1)
    assert fruit["subject"]["mention"] == hits[0]
    assert company["object"]["mention"] == hits[1]
    for pair, types, key in [(fruit, ("fruit", "place"), "k1"), (company, ("report", "company"), "k2")]:
        assert pair["article"] == PATH
        assert pair["article_version"] == lib.revision()
        assert pair["article_sha256"] == digest
        (cite,) = pair["evidence"]
        assert (cite["citation"], cite["start_line"], cite["end_line"]) == (key, 2, 2)
        for role, kind in zip(("subject", "object"), types, strict=True):
            end = pair[role]
            assert (end["role"], end["type"], end["status"]) == (role, kind, "located")
            hit = end["mention"]
            assert hit["library_id"] == "east" and hit["network_id"] == NET
            assert hit["version"] == cite["version"] == hits[0]["version"]
            assert hit["source_id"] == cite["source_id"] == hits[0]["source_id"]
            assert LINE[hit["column"] - 1 : hit["end_column"] - 1] == end["name"]
    assert lib.git.head() == before


def test_one_line_cannot_resolve_a_role_and_neither_can_two_possible_quotes(build):
    wiki(
        build.libraries["east"],
        {"k1": LINE, "k2": FIRST, "k3": SECOND},
        [FRUIT, {**FRUIT, "evidence": "k2,k3"}, {**FRUIT, "object": "苹果", "evidence": "k2"}],
    )
    hits, (line, multi, same) = build._prepare_mentions(NET, "苹果")
    assert len(hits) == 4
    for end in (line["subject"], multi["subject"], same["subject"], same["object"]):
        assert end["status"] == "undetermined" and end["mention"] is None
    assert line["object"]["mention"]["name"] == "果园"
    assert [e["citation"] for e in multi["evidence"]] == ["k2", "k3"]


@pytest.mark.parametrize(
    "change",
    [
        {"status": "pending"},
        {"status": "rejected"},
        {"network_id": OTHER},
        {"version": 99},
        {"source_id": "wrong"},
        {"path": "raw/articles/absent.md"},
        {"content_sha256": "0" * 64},
    ],
)
def test_unapproved_or_stale_mapping_removes_only_its_own_inputs(build, change):
    wiki(build.libraries["east"], {"k1": FIRST}, [FRUIT])
    build.network.list_mappings.return_value[0].update(change)
    hits, pairs = build._prepare_mentions(NET, "苹果")
    assert [m["library_id"] for m in hits] == ["west", "west"]
    assert not pairs


def test_network_selection_is_required_even_for_an_identical_file(build):
    build.network.list_libraries.return_value[0]["network_id"] = OTHER
    hits, _ = build._prepare_mentions(NET, "苹果")
    assert [m["library_id"] for m in hits] == ["west", "west"]
    assert build._prepare_mentions(OTHER, "苹果") == ([], [])


@pytest.mark.parametrize(
    "fields",
    [
        {"lore_status": "expired"},
        {"lore_status": "superseded"},
        {"lore_valid_until": "2000-01-01"},
        {"lore_valid_from": "2999-01-01"},
    ],
)
def test_noncurrent_raw_cannot_supply_a_mention_or_relation(build, fields):
    lib = build.libraries["east"]
    wiki(lib, {"k1": FIRST}, [FRUIT])
    path, data = raw_file("notes.md", BODY.encode(), ingested=date(2026, 1, 1), lore=fields)
    lib.apply({path: data}, "update", "synthetic validity")
    hits, pairs = build._prepare_mentions(NET, "苹果")
    assert [m["library_id"] for m in hits] == ["west", "west"]
    assert not pairs


@pytest.mark.parametrize(
    "quote,relation,fields",
    [
        ("不在原文中的伪造引文", FRUIT, {}),
        (FIRST, {**FRUIT, "evidence": "k1,k9"}, {}),
        (FIRST, FRUIT, {"lore_needs_recompile": "true"}),
        (FIRST, FRUIT, {"lore_status": "expired"}),
    ],
)
def test_broken_evidence_or_stale_wiki_does_not_hide_raw_hits(build, quote, relation, fields):
    wiki(build.libraries["east"], {"k1": quote}, [relation], **fields)
    hits, pairs = build._prepare_mentions(NET, "苹果")
    assert len(hits) == 4
    assert not pairs


def test_two_roles_retain_their_own_citation_keys_and_reject_an_ambiguous_name(build):
    lib = build.libraries["east"]
    row = {**FRUIT, "object": "财报", "object_type": "report", "evidence": "k1,k2"}
    wiki(lib, {"k1": FIRST, "k2": SECOND}, [row, {**row, "subject": "果园", "subject_type": "place"}])
    _, (different,) = build._prepare_mentions(NET, "果园")
    assert different["subject"]["citations"] == ["k1"]
    assert different["object"]["citations"] == ["k2"]
    _, (pair,) = build._prepare_mentions(NET, "苹果")
    assert pair["subject"]["status"] == "undetermined"
    assert pair["subject"]["citations"] == []
    assert pair["object"]["citations"] == ["k2"]
    assert pair["object"]["mention"]["name"] == "财报"


def test_original_build_documents_are_unchanged_and_summary_cannot_forge_a_role(build):
    lib = build.libraries["east"]
    wiki(lib, {"k1": FIRST}, [FRUIT])
    summary = b'{"kind":"concept-relation","article":"wiki/topics/apples.md","evidence":[]}\n'
    lib.apply({"lore/relations.jsonl": summary}, "compile", "synthetic unverified summary")
    before = build._collect(NET)
    _, (pair,) = build._prepare_mentions(NET, "苹果")
    assert pair["subject"]["type"] == "fruit"
    assert build._collect(NET) == before
    items, skipped = before
    assert [item.kind for item in items] == ["raw", "wiki", "raw"]
    assert items[0].text == items[2].text == BODY
    assert skipped[0]["reason"] == "unverifiable_relation"
    assert lib.read_bytes("lore/relations.jsonl") == summary


def test_second_file_in_one_library_needs_its_own_approval_and_offsets(build):
    lib = build.libraries["east"]
    body = "甲" * 80 + "苹果苹果苹果" + "乙" * 80
    path, data = raw_file("other.md", body.encode(), ingested=date(2026, 1, 2))
    lib.apply({path: data}, "upload", "synthetic overlapping names")
    assert build._prepare_mentions(NET, "苹果苹果") == ([], [])
    record = next(r for r in lib.sources() if r["path"] == path)
    build.network.list_mappings.return_value.append(
        {
            "network_id": NET,
            "library_id": "east",
            "status": "approved",
            "version": lib.source_versions()[path],
            "path": path,
            "source_id": record["source_id"],
            "content_sha256": record["content_sha256"],
        }
    )
    hits, _ = build._prepare_mentions(NET, "苹果")
    assert len(hits) == 7
    assert {h["source_id"] for h in hits if h["library_id"] == "east"} == {
        r["source_id"] for r in lib.sources()
    }
    hits, _ = build._prepare_mentions(NET, "苹果苹果")
    assert [m["column"] for m in hits] == [81, 83]
    assert all(m["context_offset"] == 64 and m["context"][64:68] == "苹果苹果" for m in hits)


def test_invalid_name_rejected_before_read_and_revision_change_fails_closed(build, monkeypatch):
    with pytest.raises(NetworkError, match="invalid-input"):
        build._prepare_mentions(NET, "")
    assert not build.network.mock_calls
    lib = build.libraries["east"]
    revision = lib.revision()
    monkeypatch.setattr(lib, "revision", Mock(side_effect=[revision, revision + 1]))
    with pytest.raises(NetworkError, match="version-changed"):
        build._prepare_mentions(NET, "苹果")
