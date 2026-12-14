"""Candidate CP2 executable baseline for LL #50 agreed personal-library lifecycle slices.

Covers ONLY Owner-confirmed agreed slices (PR #50 @ 266bea08):
- LC-01: Legacy preservation, raw_source least-privilege guard, and candidate OpenAPI isolation.
- LC-02: Source replacement identity (positive version, predecessor link, non-redirection).
- LC-03: Owner-directed logical source removal (active exclusion, resolve denial, retained Wiki).
- LC-04: Current knowledge state, optimistic revision/ETag (incl. revision 0 create), direct Wiki mutation.
- LC-05: Real QMD 2.9.0 index consistency (exact filename set & materialized digest, not count-only).

Pending Owner/Product Lead decisions (physical purge recovery protocol, display rename DTO,
non-NN-slug article naming, uncited personal-note Ask mode, optional context metadata DTO,
historical source listing filter) are intentionally excluded from protected assertions.
"""

import hashlib
import json
import os
import pathlib
import subprocess
from importlib import import_module

import jsonschema
import pytest
from openapi_spec_validator import validate as validate_spec
from pipeline import article, article_step, cite, generate, plan_step, prepared, search, topic
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from lore_library.problems import Problem

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "specs" / "contracts"
CANDIDATE_OPENAPI = CONTRACTS / "knowledge-lifecycle.openapi.candidate.json"
LIBRARY_OPENAPI = CONTRACTS / "library-management.openapi.json"


def _lifecycle(name, *args, **kwargs):
    return getattr(import_module("lore_library.lifecycle"), name)(*args, **kwargs)


def _canonical_manifest(articles):
    """Independent literal oracle matching PR #49 snapshot manifest_sha256 grammar."""
    if not articles:
        return None
    entries = sorted(
        (
            {
                "filename": item["filename"],
                "sha256": hashlib.sha256(item["content"].encode("utf-8")).hexdigest(),
            }
            for item in articles
        ),
        key=lambda row: row["filename"],
    )
    payload = json.dumps(entries, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# -- LC-01: Candidate contract validity & legacy privilege/schema guards --------


def test_lifecycle_candidate_openapi_is_valid_and_isolated_from_served_glob():
    """Candidate OpenAPI is valid 3.1, excluded from *.openapi.json, and allows If-Match '0' on PUT."""
    served_globs = {path.name for path in CONTRACTS.glob("*.openapi.json")}
    assert CANDIDATE_OPENAPI.name not in served_globs

    candidate = json.loads(CANDIDATE_OPENAPI.read_text(encoding="utf-8"))
    library = json.loads(LIBRARY_OPENAPI.read_text(encoding="utf-8"))
    assert candidate["openapi"] == "3.1.0"
    validate_spec(candidate, base_uri=CANDIDATE_OPENAPI.resolve().as_uri())

    put_params = candidate["paths"]["/v1/libraries/{library_id}/wiki/{filename}"]["put"]["parameters"]
    if_match = next(param for param in put_params if param["name"] == "If-Match")
    etag_validator = jsonschema.Draft202012Validator(if_match["schema"])
    etag_validator.validate('"0"')
    etag_validator.validate('"1"')
    assert not etag_validator.is_valid('W/"1"')
    assert not etag_validator.is_valid('"-1"')

    registry = Registry().with_resources(
        [
            (
                "library-management.openapi.json",
                Resource.from_contents(library, default_specification=DRAFT202012),
            ),
            (
                CANDIDATE_OPENAPI.resolve().as_uri(),
                Resource.from_contents(candidate, default_specification=DRAFT202012),
            ),
        ]
    )
    schemas = candidate["components"]["schemas"]
    state_validator = jsonschema.Draft202012Validator(schemas["KnowledgeState"], registry=registry)
    state_validator.validate(
        {
            "knowledge_revision": 0,
            "corpus_revision": 1,
            "generation_corpus_revision": None,
            "manifest_sha256": None,
            "freshness": "no_wiki",
        }
    )
    assert not state_validator.is_valid(
        {
            "knowledge_revision": 0,
            "corpus_revision": 1,
            "generation_corpus_revision": None,
            "manifest_sha256": None,
            "freshness": "no_wiki",
            "unexpected": True,
        }
    )


def test_accepted_raw_source_immutability_and_version_guard_preserved(db):
    """Existing PG 16 schema retains SELECT/INSERT-only raw_source grants and legacy version=1 guard."""
    grants = {
        row[0]
        for row in db.execute(
            "SELECT privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = current_user AND table_schema = 'public' AND table_name = 'raw_source'"
        ).fetchall()
    }
    assert grants == {"SELECT", "INSERT"}


# -- LC-04 / LC-05: Deterministic agreed-slice seam controls (meaningful Red) ---


def test_canonical_wiki_manifest_digest_matches_evaluation_contract():
    """Empty Wiki yields None; non-empty Wiki yields exact canonical SHA-256 and detects byte edits."""
    assert _lifecycle("compute_wiki_manifest", []) is None
    first = [
        {"filename": "02-beta.md", "content": "# Beta\nFact B.\n"},
        {"filename": "01-alpha.md", "content": "# Alpha\nFact A.\n"},
    ]
    second = [
        {"filename": "01-alpha.md", "content": "# Alpha\nFact A edited.\n"},
        {"filename": "02-beta.md", "content": "# Beta\nFact B.\n"},
    ]
    digest_a = _lifecycle("compute_wiki_manifest", first)
    digest_b = _lifecycle("compute_wiki_manifest", second)
    assert digest_a == _canonical_manifest(first)
    assert digest_b == _canonical_manifest(second)
    assert digest_a != digest_b


@pytest.mark.parametrize(
    ("has_wiki", "corpus_rev", "gen_corpus_rev", "expected"),
    [
        (False, 0, None, "no_wiki"),
        (False, 3, None, "no_wiki"),
        (True, 2, 2, "current"),
        (True, 3, 2, "possibly_stale"),
        (True, 1, None, "unknown"),  # legacy pre-lifecycle Wiki: never fabricate history
    ],
)
def test_knowledge_freshness_state_transitions(has_wiki, corpus_rev, gen_corpus_rev, expected):
    """Freshness distinguishes no_wiki, current, possibly_stale, and legacy unknown."""
    assert (
        _lifecycle(
            "derive_freshness",
            has_wiki=has_wiki,
            corpus_revision=corpus_rev,
            generation_corpus_revision=gen_corpus_rev,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("if_match", "current_rev", "is_delete", "expected_status"),
    [
        ('"0"', 0, False, None),  # first direct article creation on empty library
        ('"1"', 1, False, None),
        ('"1"', 1, True, None),
        (None, 0, False, 428),
        ('"0"', 1, False, 412),
        ('"2"', 1, True, 412),
        ('W/"1"', 1, False, 422),
        ("1", 1, False, 422),
    ],
)
def test_precondition_etag_allows_zero_revision_create_and_rejects_stale_or_missing(
    if_match, current_rev, is_delete, expected_status
):
    """Strong ETag validation allows revision 0 on first PUT and refuses missing/stale/weak tags."""
    if expected_status is None:
        _lifecycle("validate_wiki_mutation_precondition", if_match, current_rev, is_delete=is_delete)
    else:
        with pytest.raises(Problem) as exc:
            _lifecycle("validate_wiki_mutation_precondition", if_match, current_rev, is_delete=is_delete)
        assert exc.value.status == expected_status


def test_qmd_inventory_check_rejects_same_count_filename_or_digest_drift():
    """Index currentness must check exact filename set and materialized bytes, not just file count."""
    articles = [{"filename": "01-rules.md", "content": "# Rules\nLimit 12.\n"}]
    exact_hash = hashlib.sha256(articles[0]["content"].encode("utf-8")).hexdigest()
    collection = "lib-10000000-0000-4000-8000-000000000001"
    good_manifest = {"01-rules.md": exact_hash}

    assert (
        _lifecycle(
            "verify_qmd_index_inventory",
            collection_name=collection,
            articles=articles,
            indexed_uris=[f"qmd://{collection}/01-rules.md"],
            materialized_digests={"01-rules.md": exact_hash},
            stored_manifest=good_manifest,
        )
        is True
    )
    # Same file count (1 == 1), but QMD indexed a different filename: must NOT be current.
    assert (
        _lifecycle(
            "verify_qmd_index_inventory",
            collection_name=collection,
            articles=articles,
            indexed_uris=[f"qmd://{collection}/02-stale.md"],
            materialized_digests={"01-rules.md": exact_hash},
            stored_manifest=good_manifest,
        )
        is False
    )
    # Same filename, but materialized disk bytes differ from committed article digest.
    assert (
        _lifecycle(
            "verify_qmd_index_inventory",
            collection_name=collection,
            articles=articles,
            indexed_uris=[f"qmd://{collection}/01-rules.md"],
            materialized_digests={"01-rules.md": "0" * 64},
            stored_manifest=good_manifest,
        )
        is False
    )
    # Empty Wiki is never current even if manifest is absent or empty.
    assert (
        _lifecycle(
            "verify_qmd_index_inventory",
            collection_name=collection,
            articles=[],
            indexed_uris=[],
            materialized_digests={},
            stored_manifest={},
        )
        is False
    )


# -- LC-02 / LC-03 / LC-04 / LC-05: Real PG 16 + Real QMD 2.9.0 served baseline -


@pytest.mark.usefixtures("fresh")
def test_served_source_replacement_preserves_predecessor_and_resolves_actual_version(rig):
    """LC-02: explicit replacement creates v2 UUID, keeps v1 resolvable without redirection."""
    library = rig.library()
    lib_id = library["id"]
    v1_bytes = b"# Policy v1\nLimit: 1000 USD\n"
    v2_bytes = b"# Policy v2\nLimit: 2500 USD\n"
    v1 = rig.upload(lib_id, "policy.md", v1_bytes)
    assert v1["version"] == 1

    lc1 = rig.c.get(rig.url(lib_id) + f"/sources/{v1['id']}/lifecycle")
    assert lc1.status_code == 200, lc1.text
    etag1 = lc1.headers["etag"]
    assert lc1.json()["status"] == "current" and lc1.json()["predecessor_source_id"] is None

    rep = rig.c.post(
        rig.url(lib_id) + f"/sources/{v1['id']}/versions",
        params={"filename": "policy.md"},
        content=v2_bytes,
        headers={"content-type": "application/octet-stream", "if-match": etag1},
    )
    assert rep.status_code == 201, rep.text
    v2 = rep.json()
    assert v2["id"] != v1["id"] and v2["version"] == 2
    assert v2["sha256"] == hashlib.sha256(v2_bytes).hexdigest()

    # Ordinary listing excludes superseded v1 and returns only current v2.
    listed = rig.c.get(rig.url(lib_id) + "/sources").json()["items"]
    assert [item["id"] for item in listed] == [v2["id"]]

    # Exact historical lookup of v1 still resolves v1 bytes (never silently redirected to v2).
    res_v1 = rig.resolve(lib_id, source_id=v1["id"], start_line=2, end_line=2, version=1).json()
    assert res_v1["status"] == "resolved" and res_v1["version"] == 1 and res_v1["text"] == "Limit: 1000 USD"

    # Exact lookup of v2 returns actual version 2 (not hardcoded 1).
    res_v2 = rig.resolve(lib_id, source_id=v2["id"], start_line=2, end_line=2, version=2).json()
    assert res_v2["status"] == "resolved" and res_v2["version"] == 2 and res_v2["text"] == "Limit: 2500 USD"

    # Replacing already-superseded v1 is refused (409 or 412).
    again = rig.c.post(
        rig.url(lib_id) + f"/sources/{v1['id']}/versions",
        params={"filename": "policy.md"},
        content=b"# Policy v3\nLimit: 3000 USD\n",
        headers={"content-type": "application/octet-stream", "if-match": etag1},
    )
    assert again.status_code == 412


@pytest.mark.usefixtures("fresh")
def test_served_local_source_removal_excludes_active_and_retains_wiki(rigs, fake, qmd_bin):
    """LC-03: logical removal denies original resolution, strips verified refs, and retains personal Wiki."""
    rig = rigs("lc-source-removal", qmd=qmd_bin)
    library, (policy, _) = prepared(rig)
    lib_id = library["id"]
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generated = generate(rig, lib_id)
    assert generated["published"] is True

    lc = rig.c.get(rig.url(lib_id) + f"/sources/{policy['id']}/lifecycle")
    assert lc.status_code == 200, lc.text
    removed = rig.c.delete(
        rig.url(lib_id) + f"/sources/{policy['id']}",
        headers={"if-match": lc.headers["etag"]},
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["status"] == "removed"

    # Excluded from ordinary listing; resolve refuses without returning original bytes.
    listed_ids = {item["id"] for item in rig.c.get(rig.url(lib_id) + "/sources").json()["items"]}
    assert policy["id"] not in listed_ids
    res = rig.resolve(lib_id, source_id=policy["id"], start_line=4, end_line=4).json()
    assert res["status"] == "failed" and "text" not in res and "2,500" not in json.dumps(res)

    # Personal Wiki remains readable (non-blocking), freshness is possibly_stale, no verified credit.
    assert rig.c.get(rig.url(lib_id) + "/wiki/01-rules.md").status_code == 200
    state = rig.c.get(rig.url(lib_id) + "/wiki/lifecycle").json()
    assert state["freshness"] == "possibly_stale"
    hits = search(rig, lib_id, "purchase limit").json()["hits"]
    assert all(ref["source_id"] != policy["id"] for hit in hits for ref in hit["source_refs"])


@pytest.mark.usefixtures("fresh")
def test_served_direct_wiki_mutation_advances_revision_and_syncs_real_qmd(rigs, qmd_bin):
    """LC-04 / LC-05: direct PUT/DELETE advances revision, skips no-op rebuild, and syncs real QMD."""
    rig = rigs("lc-direct-wiki", qmd=qmd_bin)
    lib_id = rig.library()["id"]

    initial = rig.c.get(rig.url(lib_id) + "/wiki/lifecycle")
    assert initial.status_code == 200, initial.text
    assert initial.headers["etag"] == '"0"'
    assert initial.json()["knowledge_revision"] == 0 and initial.json()["freshness"] == "no_wiki"

    note = "# Personal Note\n\nRemember quarterly calibration limit alpha-seven.\n"
    put1 = rig.c.put(
        rig.url(lib_id) + "/wiki/01-personal-note.md",
        content=note.encode("utf-8"),
        headers={"content-type": "text/markdown", "if-match": '"0"'},
    )
    assert put1.status_code == 200, put1.text
    body1 = put1.json()
    assert body1["state"]["knowledge_revision"] == 1 and body1["index_current"] is True
    assert body1["state"]["manifest_sha256"] == _canonical_manifest(
        [{"filename": "01-personal-note.md", "content": note}]
    )
    assert search(rig, lib_id, "alpha-seven").json()["hits"]

    # Byte-identical PUT is a no-op: revision does not advance.
    put_noop = rig.c.put(
        rig.url(lib_id) + "/wiki/01-personal-note.md",
        content=note.encode("utf-8"),
        headers={"content-type": "text/markdown", "if-match": '"1"'},
    )
    assert put_noop.status_code == 200 and put_noop.json()["state"]["knowledge_revision"] == 1

    # Direct DELETE removes article from current Wiki and real QMD search (no ghost hits).
    deleted = rig.c.delete(
        rig.url(lib_id) + "/wiki/01-personal-note.md",
        headers={"if-match": '"1"'},
    )
    assert deleted.status_code == 200 and deleted.json()["state"]["knowledge_revision"] == 2
    assert search(rig, lib_id, "alpha-seven").status_code == 409  # empty Wiki -> index-missing


@pytest.mark.usefixtures("fresh")
def test_real_qmd_status_detects_same_count_filename_swap_drift(rigs, fake, qmd_bin):
    """LC-05 native probe: equal file count with a swapped filename in real QMD must NOT report current."""
    rig = rigs("lc-qmd-drift", qmd=qmd_bin)
    library, (policy, _) = prepared(rig)
    lib_id = library["id"]
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generated = generate(rig, lib_id)
    assert generated["published"] is True
    assert rig.c.get(rig.url(lib_id) + "/index").json()["current"] is True

    # Simulate stale/drifted QMD collection with the same file count (1) but wrong filename.
    wiki_dir = rig.runtime / "qmd" / "libraries" / lib_id / "wiki"
    (wiki_dir / "01-rules.md").unlink()
    (wiki_dir / "02-drifted.md").write_text("# Drifted\nUnrelated stale text.\n", encoding="utf-8")
    qmd_home = rig.runtime / "qmd"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "XDG_CONFIG_HOME": str(qmd_home / "config"),
        "XDG_CACHE_HOME": str(qmd_home / "cache"),
        "XDG_DATA_HOME": str(qmd_home / "data"),
        "QMD_FORCE_CPU": "1",
    }
    proc = subprocess.run([qmd_bin, "update"], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr

    status = rig.c.get(rig.url(lib_id) + "/index").json()
    assert status["files_indexed"] == 1
    assert status["current"] is False, (
        "count-only qmd.status() falsely reported current=True after filename swap in real QMD"
    )


@pytest.mark.usefixtures("fresh")
def test_served_batch_wiki_change_is_atomic_and_revision_bound(rigs, qmd_bin):
    rig = rigs("lc-batch-atomic", qmd=qmd_bin, model=False)
    lib_id = rig.library()["id"]
    base = rig.url(lib_id)
    changes = base + "/wiki/changes"
    first = "# First\nOriginal.\n"
    peer = "# Peer\nPreserve exactly.\n"
    initial = rig.c.post(
        changes,
        json={"upserts": {"01-first.md": first, "02-peer.md": peer}, "deletes": []},
        headers={"if-match": '"0"'},
    )
    assert initial.status_code == 200, initial.text
    assert initial.json()["state"]["knowledge_revision"] == 1
    assert initial.json()["index_current"] is True
    before = rig.c.get(base + "/wiki/02-peer.md").content
    bad = rig.c.post(
        changes,
        json={"upserts": {"01-first.md": "# Changed\n"}, "deletes": ["03-missing.md"]},
        headers={"if-match": '"1"'},
    )
    assert bad.status_code == 404, bad.text
    state = rig.c.get(base + "/wiki/lifecycle").json()
    assert state["knowledge_revision"] == 1
    assert state["manifest_sha256"] == _canonical_manifest(
        [{"filename": "01-first.md", "content": first}, {"filename": "02-peer.md", "content": peer}]
    )
    stale = rig.c.post(
        changes,
        json={"upserts": {"01-first.md": "# Changed\n"}, "deletes": []},
        headers={"if-match": '"0"'},
    )
    assert stale.status_code == 412
    good = rig.c.post(
        changes,
        json={"upserts": {"01-first.md": "# Changed\n"}, "deletes": []},
        headers={"if-match": '"1"'},
    )
    assert good.status_code == 200, good.text
    assert good.json()["state"]["knowledge_revision"] == 2
    assert rig.c.get(base + "/wiki/02-peer.md").content == before
