"""Candidate executable baseline for LL-F25 deterministic signals and optional personal maintenance.

Source: https://github.com/Stellatopia/lore-library/issues/15#issuecomment-7657945272
        https://github.com/Stellatopia/lore-library/issues/15#issuecomment-7657909472
Controls covered:
- Closed schema guard rejecting fabricated numeric confidence / factual-falsity verdicts (PASS).
- Live native PG 16 + QMD 2.9.0 reuse proof of deterministic wiki.scan() and index status (model=False, PASS).
- Zero-scheduler / zero-external-dependency boundary guard on maintenance module (PASS).
- Deterministic signal, honest uncertainty, inspect-only, scoped apply, and no-op idempotence
  baseline controls (meaningful Red via NotImplementedError).
"""

import ast
import json
import pathlib
from importlib import import_module

import jsonschema
import pytest

from lore_library.knowledge import wiki

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "specs" / "contracts" / "proactive-maintenance.schema.json"
MAINTENANCE_MODULE = ROOT / "lore_library" / "knowledge" / "maintenance.py"

LIBRARY_A = "10000000-0000-4000-8000-000000000001"
LIBRARY_B = "10000000-0000-4000-8000-000000000002"
SRC_V1 = "20000000-0000-4000-8000-000000000001"
SRC_V2 = "20000000-0000-4000-8000-000000000002"
SRC_REMOVED = "20000000-0000-4000-8000-000000000003"
SRC_EXPIRING = "20000000-0000-4000-8000-000000000004"
SRC_UNCITED = "20000000-0000-4000-8000-000000000005"
SRC_NO_EXPIRY = "20000000-0000-4000-8000-000000000006"


def _maint(name, *args, **kwargs):
    return getattr(import_module("lore_library.knowledge.maintenance"), name)(*args, **kwargs)


def _schema_validator():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


# -- Schema, zero-scheduler, and live native PG/QMD reuse proofs (PASS) ---------


def test_proactive_maintenance_schema_forbids_numeric_confidence_and_truth_verdicts():
    """F25 schema validates bounded signal reports and rejects numeric confidence or extra fields."""
    validator = _schema_validator()
    signal = {
        "finding_kind": "declared_expiry_reached",
        "locator": {
            "filename": None,
            "wiki_line": None,
            "source_id": SRC_EXPIRING,
            "successor_source_id": None,
        },
        "observed_knowledge_revision": 2,
        "observed_corpus_revision": 4,
        "evidence": "Declared effective_until 2026-01-01 precedes as_of 2026-06-01.",
        "limitation": "Declared expiry is metadata only and does not prove factual falsity.",
        "proposed_action": "review_declared_expiry",
        "model_invoked": False,
    }
    report = {
        "schema_version": 1,
        "contract_type": "maintenance_health_report",
        "library_id": LIBRARY_A,
        "mode": "inspect_only",
        "observed_knowledge_revision": 2,
        "observed_corpus_revision": 4,
        "as_of": "2026-06-01",
        "mutated": False,
        "model_invoked": False,
        "signals": [signal],
    }
    validator.validate(signal)
    validator.validate(report)

    # Numeric confidence / automated truth verdict fields are prohibited in personal F25.
    assert not validator.is_valid({**signal, "confidence_score": 0.92})
    assert not validator.is_valid({**signal, "fact_verdict": "false"})
    assert not validator.is_valid({**report, "model_invoked": True})
    assert not validator.is_valid({**report, "mutated": True})


def test_maintenance_module_has_no_scheduler_or_forbidden_external_dependencies():
    """F25 boundary: no background scheduler, timer, AIComposeKit, or paid model client imports."""
    tree = ast.parse(MAINTENANCE_MODULE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {"threading", "sched", "apscheduler", "celery", "ai_compose_kit", "httpx", "urllib"}
    assert imported.isdisjoint(forbidden)


def test_native_wiki_scan_and_qmd_status_work_deterministically_without_model(rigs, qmd_bin):
    """F25 native reuse proof: citation scanner and QMD status operate deterministically with model=False."""
    rig = rigs("f25-native-reuse", model=False, qmd=qmd_bin)
    lib_id = rig.library()["id"]
    src = rig.upload(lib_id, "policy.md", b"# Policy\nLine 2: limit 12\n")

    # wiki.scan() deterministically locates exact UUID + line spans with zero model calls.
    sample_md = f"# Summary\n\nRule: limit 12 [[src:{src['id']}#L2]].\nStale: [[src:{SRC_REMOVED}#L1]].\n"
    scanned = wiki.scan(
        sample_md,
        lambda sid, start, end: {"source_id": sid, "start_line": start, "end_line": end},
    )
    assert [(item["wiki_line"], item["source_id"], item["start_line"]) for item in scanned] == [
        (3, src["id"], 2),
        (4, SRC_REMOVED, 1),
    ]

    # Real QMD index status reports noncurrent on unindexed library with zero model configured.
    idx = rig.c.get(rig.url(lib_id) + "/index").json()
    assert idx["engine"] == "qmd" and idx["mode"] == "bm25" and idx["current"] is False


# -- F25 Deterministic Signal & Optional Maintenance Controls (meaningful Red) --


def test_deterministic_signals_distinguish_superseded_removed_uncited_expired_and_index():
    """F25 test 1: distinct deterministic signals with honest limitations and zero model calls."""
    articles = [
        {
            "filename": "01-rules.md",
            "content": (
                "# Rules\n"
                f"Old policy [[src:{SRC_V1}#L2]].\n"
                f"Deleted ref [[src:{SRC_REMOVED}#L1]].\n"
                f"Out of bounds [[src:{SRC_EXPIRING}#L99]].\n"
            ),
        },
        {
            "filename": "02-personal-note.md",
            "content": "# Personal Note\n\nUncited owner note remains completely valid.\n",
        },
    ]
    sources = [
        {
            "source_id": SRC_V1,
            "status": "superseded",
            "successor_source_id": SRC_V2,
            "line_count": 5,
            "effective_until": None,
        },
        {
            "source_id": SRC_V2,
            "status": "current",
            "successor_source_id": None,
            "line_count": 5,
            "effective_until": None,
        },
        {
            "source_id": SRC_REMOVED,
            "status": "removed",
            "successor_source_id": None,
            "line_count": 3,
            "effective_until": None,
        },
        {
            "source_id": SRC_EXPIRING,
            "status": "current",
            "successor_source_id": None,
            "line_count": 4,
            "effective_until": "2026-01-01",
        },
        {
            "source_id": SRC_UNCITED,
            "status": "current",
            "successor_source_id": None,
            "line_count": 2,
            "effective_until": None,
        },
        {
            "source_id": SRC_NO_EXPIRY,
            "status": "current",
            "successor_source_id": None,
            "line_count": 2,
            "effective_until": None,
        },
    ]
    report = _maint(
        "collect_deterministic_signals",
        library_id=LIBRARY_A,
        knowledge_revision=2,
        corpus_revision=5,
        articles=articles,
        sources=sources,
        index_current=False,
        as_of="2026-06-01",
    )
    _schema_validator().validate(report)
    assert report["mutated"] is False and report["model_invoked"] is False

    by_kind = {}
    for sig in report["signals"]:
        by_kind.setdefault(sig["finding_kind"], []).append(sig)

    assert len(by_kind["stale_reference_superseded"]) == 1
    assert by_kind["stale_reference_superseded"][0]["locator"] == {
        "filename": "01-rules.md",
        "wiki_line": 2,
        "source_id": SRC_V1,
        "successor_source_id": SRC_V2,
    }
    assert len(by_kind["broken_reference_removed"]) == 1
    assert by_kind["broken_reference_removed"][0]["locator"]["source_id"] == SRC_REMOVED
    assert len(by_kind["broken_reference_invalid_range"]) == 1
    assert by_kind["broken_reference_invalid_range"][0]["locator"]["source_id"] == SRC_EXPIRING
    assert {s["locator"]["source_id"] for s in by_kind["unreferenced_current_source"]} == {
        SRC_V2,
        SRC_UNCITED,
        SRC_NO_EXPIRY,
    }
    assert [s["locator"]["source_id"] for s in by_kind["declared_expiry_reached"]] == [SRC_EXPIRING]
    assert len(by_kind["index_noncurrent"]) == 1

    # Uncited personal note emits ZERO false-positive findings.
    assert all(sig["locator"]["filename"] != "02-personal-note.md" for sig in report["signals"])


@pytest.mark.parametrize(
    "problem_type",
    [
        "urn:lorelibrary:problem:runtime-unavailable",
        "urn:lorelibrary:problem:index-missing",
        "urn:lorelibrary:problem:persistence-unavailable",
        "urn:lorelibrary:problem:runtime-busy",
    ],
)
def test_retrieval_or_runtime_failure_is_never_classified_as_knowledge_gap(problem_type):
    """F25 test 2: operational query/index failure is operational_unavailable, never knowledge_gap."""
    classification = _maint("classify_query_failure_signal", problem_type)
    assert classification == "operational_unavailable"
    assert "gap" not in classification


def test_inspect_only_never_mutates_and_apply_preserves_peers_and_noop_skips_rebuild():
    """F25 test 2 & 3: inspect_only does not mutate; apply preserves peers; no-op skips QMD rebuild."""
    peer_note = "# Personal Note\n\nKeep my exact uncited personal text untouched.\n"
    current = {
        "01-rules.md": "# Rules\nLimit: 1000 USD.\n",
        "02-personal-note.md": peer_note,
    }
    inspect_plan = _maint(
        "plan_maintenance_apply",
        mode="inspect_only",
        library_id=LIBRARY_A,
        expected_knowledge_revision=3,
        current_articles=current,
        current_revision=3,
        authorized_scope=None,
        change_set=None,
    )
    _schema_validator().validate(inspect_plan)
    assert inspect_plan["mutated"] is False and inspect_plan["rebuild_required"] is False
    assert inspect_plan["resulting_revision"] == 3

    # Scoped owner-directed apply updates only 01-rules.md without review gate.
    applied = _maint(
        "plan_maintenance_apply",
        mode="apply",
        library_id=LIBRARY_A,
        expected_knowledge_revision=3,
        current_articles=current,
        current_revision=3,
        authorized_scope={"kind": "selected_articles", "filenames": ["01-rules.md"]},
        change_set={
            "library_id": LIBRARY_A,
            "schema_version": 1,
            "contract_type": "maintenance_change_set",
            "expected_knowledge_revision": 3,
            "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
            "upserts": {"01-rules.md": "# Rules\nLimit: 2500 USD.\n"},
            "deletes": [],
        },
    )
    _schema_validator().validate(applied)
    assert applied["mutated"] is True and applied["rebuild_required"] is True
    assert applied["changed_filenames"] == ["01-rules.md"]
    assert applied["preserved_filenames"] == ["02-personal-note.md"]
    assert applied["resulting_revision"] == 4

    # Repeated byte-identical apply is a no-op: no revision bump and no QMD rebuild.
    noop = _maint(
        "plan_maintenance_apply",
        mode="apply",
        library_id=LIBRARY_A,
        expected_knowledge_revision=3,
        current_articles=current,
        current_revision=3,
        authorized_scope={"kind": "selected_articles", "filenames": ["01-rules.md"]},
        change_set={
            "library_id": LIBRARY_A,
            "schema_version": 1,
            "contract_type": "maintenance_change_set",
            "expected_knowledge_revision": 3,
            "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
            "upserts": {"01-rules.md": "# Rules\nLimit: 1000 USD.\n"},
            "deletes": [],
        },
    )
    _schema_validator().validate(noop)
    assert noop["mutated"] is False and noop["rebuild_required"] is False
    assert noop["resulting_revision"] == 3


@pytest.mark.parametrize(
    ("reason", "kwargs"),
    [
        (
            "stale-revision",
            {
                "expected_knowledge_revision": 2,
                "change_set": {
                    "library_id": LIBRARY_A,
                    "schema_version": 1,
                    "contract_type": "maintenance_change_set",
                    "expected_knowledge_revision": 3,
                    "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
                    "upserts": {"01-rules.md": "# Updated\n"},
                    "deletes": [],
                },
            },
        ),
        (
            "out-of-scope-peer",
            {
                "expected_knowledge_revision": 3,
                "change_set": {
                    "library_id": LIBRARY_A,
                    "schema_version": 1,
                    "contract_type": "maintenance_change_set",
                    "expected_knowledge_revision": 3,
                    "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
                    "upserts": {"02-personal-note.md": "# Clobbered\n"},
                    "deletes": [],
                },
            },
        ),
        (
            "cross-library",
            {
                "expected_knowledge_revision": 3,
                "change_set": {
                    "library_id": LIBRARY_B,
                    "schema_version": 1,
                    "contract_type": "maintenance_change_set",
                    "expected_knowledge_revision": 3,
                    "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
                    "upserts": {"01-rules.md": "# Foreign\n"},
                    "deletes": [],
                },
            },
        ),
        (
            "unauthorized-source-purge",
            {
                "expected_knowledge_revision": 3,
                "change_set": {
                    "library_id": LIBRARY_A,
                    "schema_version": 1,
                    "contract_type": "maintenance_change_set",
                    "expected_knowledge_revision": 3,
                    "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
                    "upserts": {},
                    "deletes": [],
                    "purge_sources": [SRC_REMOVED],
                },
            },
        ),
    ],
)
def test_stale_out_of_scope_cross_library_or_purge_apply_is_refused(reason, kwargs):
    """F25 test 5 & 6: stale revision, out-of-scope edit, cross-library write, or purge refuses."""
    current = {"01-rules.md": "# Rules\n", "02-personal-note.md": "# Note\n"}
    with pytest.raises(ValueError):
        _maint(
            "plan_maintenance_apply",
            mode="apply",
            library_id=LIBRARY_A,
            current_articles=current,
            current_revision=3,
            authorized_scope={"kind": "selected_articles", "filenames": ["01-rules.md"]},
            **kwargs,
        )
