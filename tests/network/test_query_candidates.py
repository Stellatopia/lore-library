"""Request-scoped mention positions from actual file/PG builds and bounded HTTP retrieval."""

import hashlib
import json
from datetime import date

import psycopg
import pytest
from network.test_query import (
    COLLECTION,
    SAMPLE_DATE,
    apply_relation_article,
    build_network,
    chunk_entry,
    data_for,
    inserted,
    prepared_world,
    relation_article_text,
    relation_query,
    uploaded,
)
from network.test_query import (
    fake_lightrag as fake_lightrag,
)
from network.test_query import (
    network_db as network_db,
)

ARTICLE = "wiki/topics/fruit-and-industry.md"
LINES = ["果园采收苹果。", "苹果发布终端。", "苹果和苹果都列入记录。"]


@pytest.fixture
def mentions(tmp_path, monkeypatch, network_db, fake_lightrag):
    network_db.migrate()
    monkeypatch.setattr("lore_library.network.candidates.today", lambda: SAMPLE_DATE)
    with prepared_world(tmp_path, monkeypatch) as world:
        raw = {}
        text = "\n".join(LINES) + "\n"
        for side in ("a", "b"):
            lib = world.libraries[side]["id"]
            parameters = {"valid_until": SAMPLE_DATE.isoformat()} if side == "a" else {}
            raw[side] = uploaded(world.client, lib, "mentions.md", text.encode(), **parameters)
        source = raw["a"]["path"]
        citations = [(f"k{i}", line, source, i, i) for i, line in enumerate(LINES, 1)]
        relations = [
            {
                "subject": "苹果",
                "subject_type": "thing",
                "verb": "related",
                "object": other,
                "object_type": "thing",
                "evidence": f"k{i}",
            }
            for i, other in enumerate(["果园", "终端", "记录"], 1)
        ]
        article = relation_article_text(
            "合成专题", "水果[^k1]和企业[^k2]以及重名记录[^k3]。", [source], citations, relations
        )
        apply_relation_article(world, "a", ARTICLE, article)
        setup = build_network(world, network_db, fake_lightrag)
        service = relation_query(network_db, world, setup)

        def run(sides=("a",), question="苹果", fragment=None, entities=(), extra=None, wiki=False, **limits):
            paths = [
                setup["by_path"][(world.libraries[k]["id"], ARTICLE if wiki else raw[k]["path"])][
                    "file_source"
                ]
                for k in sides
            ]
            chunks = (
                [chunk_entry(inserted(fake_lightrag, p), content=fragment) for p in paths]
                if fragment
                else None
            )
            data = data_for(fake_lightrag, paths, chunks=chunks, entities=entities)
            if extra:
                data["chunks"].append(extra)
            fake_lightrag.script(data)
            found = service.materials(setup["network"]["id"], question)
            return service.mention_candidates(
                setup["network"]["id"],
                question,
                found,
                **dict({"expansion_budget": 180, "result_budget": 40}, **limits),
            )

        yield world, setup, raw, run, fake_lightrag


def test_distinct_positions_roles_and_request_local_payload(mentions):
    world, setup, raw, run, fake = mentions
    result = run(sides=("a", "b"))
    assert not result["truncated"]
    candidates = result["candidates"]
    direct = [c for c in candidates if c["endpoint"] is None]
    for side in ("a", "b"):
        assert [
            (c["line"], c["column"]) for c in direct if c["library_id"] == world.libraries[side]["id"]
        ] == [(1, 5), (2, 1), (3, 1), (3, 4)]
    ends = [c for c in candidates if c["endpoint"]]
    assert [(c["name"], c["endpoint"]["position"], c["endpoint"]["role"]) for c in ends] == [
        ("苹果", 0, "subject"),
        ("果园", 0, "object"),
        ("苹果", 1, "subject"),
        ("终端", 1, "object"),
        ("记录", 2, "object"),
    ]
    assert all(
        c["endpoint"]["article"] == ARTICLE
        and c["endpoint"]["article_version"] > 0
        and c["endpoint"]["type"] == "thing"
        for c in ends
    )
    assert all(c["source_id"] == raw["a"]["id"] for c in ends)
    assert len({c["ref"] for c in candidates}) == len(candidates)
    for c, payload in zip(candidates, result["model_inputs"], strict=True):
        assert set(payload) == {"ref", "mention", "context", "offset"}
        assert payload["ref"] == c["ref"]
        assert payload["context"][payload["offset"] : payload["offset"] + len(c["name"])] == c["name"]
        assert LINES[c["line"] - 1][c["column"] - 1 : c["end_column"] - 1] == c["name"]
    source = setup["by_path"][(world.libraries["a"]["id"], raw["a"]["path"])]["file_source"]
    literal = run(
        question="这行有哪些提及？",
        fragment=LINES[1],
        entities=[
            {"entity_name": "终端", "file_path": source, "description": "untrusted description"},
        ],
    )
    assert [c["name"] for c in literal["candidates"] if not c["endpoint"]] == ["终端"]
    assert {c["endpoint"]["position"] for c in literal["candidates"] if c["endpoint"]} == {1}
    assert "untrusted description" not in str(literal["model_inputs"])


def test_ambiguous_fragment_budgets_and_rejected_hits(mentions):
    world, setup, raw, run, fake = mentions
    assert run(fragment="苹果")["candidates"] == []
    rogue = {"chunk_id": "elsewhere", "file_path": "other-network", "content": "不应外传的苹果"}
    assert "不应外传" not in str(run(extra=rogue))
    for options, reason in [
        ({"result_budget": 1}, "result_budget"),
        ({"expansion_budget": 1}, "expansion_budget"),
        ({"evidence_chars": 0}, "evidence_chars"),
    ]:
        clipped = run(**options)
        assert clipped["truncated"] and clipped["truncated_by"] == reason
        assert len(clipped["candidates"]) <= 1
    lib = world.libraries["a"]["id"]
    expired = world.client.post(f"{COLLECTION}/{lib}/sources/{raw['a']['id']}/expire", json={})
    assert expired.status_code == 200
    assert run()["candidates"] == []


def test_wiki_hit_uses_only_the_footnote_in_the_retrieved_fragment(mentions):
    _, _, raw, run, _ = mentions
    found = run(wiki=True, fragment="企业[^k2]")
    assert [(c["name"], c["endpoint"] and c["endpoint"]["role"]) for c in found["candidates"]] == [
        ("苹果", None),
        ("苹果", "subject"),
        ("终端", "object"),
    ]
    assert all(c["source_id"] == raw["a"]["id"] and c["line"] == 2 for c in found["candidates"])
    assert run(wiki=True, fragment="合成专题")["candidates"] == []


@pytest.mark.parametrize("scope", ["pending", "unselected", "wrong-version", "missing-index-record"])
def test_unavailable_source_cannot_supply_direct_or_related_mentions(mentions, network_db, scope):
    world, setup, raw, run, _ = mentions
    network, library = setup["network"]["id"], world.libraries["a"]["id"]
    with psycopg.connect(network_db.runtime_dsn) as conn:
        if scope == "unselected":
            conn.execute(
                "DELETE FROM network_library WHERE network_id=%s AND library_id=%s", (network, library)
            )
        elif scope == "missing-index-record":
            conn.execute(
                "UPDATE network_index_document SET deleted_at=now() WHERE network_id=%s AND library_id=%s",
                (network, library),
            )
        else:
            condition = "status='pending'" if scope == "pending" else "version=version+1"
            conn.execute(
                "UPDATE network_source SET "
                + condition
                + " WHERE network_id=%s AND library_id=%s AND source_id=%s",
                (network, library, raw["a"]["id"]),
            )
    found = run(sides=("a", "b"))
    assert {c["library_id"] for c in found["candidates"]} == {world.libraries["b"]["id"]}
    assert not any(c["endpoint"] for c in found["candidates"])
    assert run(wiki=True)["candidates"] == []


@pytest.mark.parametrize("change", ["position", "stale-summary", "rejected-wiki"])
def test_changed_relation_preserves_independently_located_original(mentions, change):
    world, _, _, run, _ = mentions
    lib = world.client.app.state.libraries.get(world.libraries["a"]["id"])
    if change == "rejected-wiki":
        article = lib.read_bytes(ARTICLE).decode().replace("---\n", "---\nlore_status: rejected\n", 1)
        apply_relation_article(world, "a", ARTICLE, article)
    else:
        rows = [json.loads(line) for line in lib.read_bytes("lore/relations.jsonl").splitlines()]
        row = next(row for row in rows if row["kind"] == "concept-relation")
        if change == "position":
            row["n"] = 1
        else:
            row["subject"] = "编译后出现的名字"
        lib.apply(
            {"lore/relations.jsonl": "\n".join(json.dumps(row) for row in rows).encode()},
            "compile",
            "synthetic changed relation",
        )
    result = run()
    direct = [c for c in result["candidates"] if not c["endpoint"]]
    endpoints = [c["endpoint"] for c in result["candidates"] if c["endpoint"]]
    assert len(direct) == 4
    if change == "position":
        assert {e["position"] for e in endpoints} == {1, 2}
    else:
        assert endpoints == []


def test_validity_window_applies_to_raw_and_wiki_originals(mentions, monkeypatch):
    world, _, _, run, _ = mentions
    assert run(wiki=True)["candidates"]
    monkeypatch.setattr("lore_library.network.candidates.today", lambda: date(2026, 12, 25))
    found = run(sides=("a", "b"))
    assert {c["library_id"] for c in found["candidates"]} == {world.libraries["b"]["id"]}
    assert run(wiki=True)["candidates"] == []


def test_changed_approval_during_candidate_preparation_is_detected(mentions, network_db, monkeypatch):
    from lore_library.network import candidates
    from lore_library.network.service import NetworkError

    world, setup, raw, run, _ = mentions
    prepare = candidates.prepare_mentions

    def revoke(*args, **kwargs):
        result = prepare(*args, **kwargs)
        assert result["candidates"]
        with psycopg.connect(network_db.runtime_dsn) as conn:
            conn.execute(
                "UPDATE network_source SET status='pending' "
                "WHERE network_id=%s AND library_id=%s AND source_id=%s",
                (setup["network"]["id"], world.libraries["a"]["id"], raw["a"]["id"]),
            )
        return result

    monkeypatch.setattr(candidates, "prepare_mentions", revoke)
    with pytest.raises(NetworkError, match="index-changed"):
        run()


def test_prepare_consumes_only_supplied_current_build_without_remote_calls(mentions, network_db, monkeypatch):
    from lore_library.network.service import NetworkError

    world, setup, raw, _, remote = mentions
    network = setup["network"]["id"]
    library = world.client.app.state.libraries.get(world.libraries["a"]["id"])
    doc = setup["by_path"][(world.libraries["a"]["id"], raw["a"]["path"])]
    service = relation_query(network_db, world, setup)
    remote.script(data_for(remote, [doc["file_source"]]))
    materials = service.materials(network, "苹果")
    before = (library.revision(), setup["index"].status(network))

    def unexpected(*args, **kwargs):
        pytest.fail("candidate preparation called HTTP or model setup")

    monkeypatch.setattr(service.lightrag, "_request", unexpected)
    monkeypatch.setattr("lore_library.network.query.HttpModel.from_env", unexpected)
    options = {"expansion_budget": 100, "result_budget": 40}
    found = service.mention_candidates(network, "苹果", materials, **options)
    assert found["candidates"] and before == (library.revision(), setup["index"].status(network))
    for changed in [{"network_id": "other"}, {"build_id": "older"}]:
        with pytest.raises(NetworkError, match="index-changed"):
            service.mention_candidates(network, "苹果", dict(materials, **changed), **options)


@pytest.mark.parametrize("drift", ["legacy", "subject_type", "object_type"])
def test_typed_endpoints_require_the_built_wiki_file(mentions, network_db, drift):
    world, setup, _, run, _ = mentions
    library_id = world.libraries["a"]["id"]
    library = world.client.app.state.libraries.get(library_id)
    network = setup["network"]["id"]
    article = library.read_bytes(ARTICLE)
    with psycopg.connect(network_db.runtime_dsn) as conn:
        row = conn.execute(
            "SELECT wiki_file_sha256 FROM network_index_document "
            "WHERE network_id=%s AND library_id=%s AND path=%s",
            (network, library_id, ARTICLE),
        ).fetchone()
        assert row == (hashlib.sha256(article).hexdigest(),)
        if drift == "legacy":
            conn.execute(
                "UPDATE network_index_document SET wiki_file_sha256=NULL "
                "WHERE network_id=%s AND library_id=%s AND path=%s",
                (network, library_id, ARTICLE),
            )
    if drift != "legacy":
        original = article.decode()
        changed = original.replace(f'{drift}: "thing"', f'{drift}: "company"', 1)
        assert changed != original
        apply_relation_article(world, "a", ARTICLE, changed)
    result = run()
    assert len(result["candidates"]) == 4 and all(c["endpoint"] is None for c in result["candidates"])
    assert run(wiki=True, fragment="企业[^k2]")["candidates"] == []
    assert setup["index"].rebuild(network)["status"] == "succeeded"
    docs = setup["index"].status(network)["documents"]
    setup["by_path"] = {(d["library_id"], d["path"]): d for d in docs}
    endpoints = [c["endpoint"] for c in run()["candidates"] if c["endpoint"]]
    expected = hashlib.sha256(library.read_bytes(ARTICLE)).hexdigest()
    assert endpoints and all(e["article_sha256"] == expected for e in endpoints)
    if drift != "legacy":
        assert any(e["role"] == drift.removesuffix("_type") and e["type"] == "company" for e in endpoints)
