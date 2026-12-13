"""Candidate CP2 test-first baseline for PR #49 capture, replay, and assessment (CAP-02/03, REP-01/02).

Local private capture, immutable-bundle replay and snapshot-bound ranked scoring. Product behavior
is expected meaningful Red on the named seam until applicable CP1/CP2 approval and implementation.
"""

import hashlib
import json
from importlib import import_module

import pytest
from test_evaluation_dataset import write_bundle
from test_evaluation_evidence import record as operation_record
from test_evaluation_evidence import validator as primitive_validator
from test_evaluation_integration_schema import (
    ARTIFACT_C,
    LIBRARY,
    OPERATION,
    STAMP,
    _validator,
    sample_observation,
    sample_profile,
)

OBS_A = OPERATION
SOURCE = "20000000-0000-4000-8000-000000000011"
RUN_ID = "30000000-0000-4000-8000-000000000011"
REPORT_ID = "50000000-0000-4000-8000-000000000014"
MANIFEST_RUN_ID = "50000000-0000-4000-8000-000000000015"
RUN_START_ID = "50000000-0000-4000-8000-000000000016"
JUDGMENT_ID = "50000000-0000-4000-8000-000000000017"
PRODUCT_REV = "91c461ed7a55c6d6659279bcc03f542318b5069e"


def _capture(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.capture"), name)(*args, **kwargs)


def _replay(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.replay"), name)(*args, **kwargs)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _save(bundle, rel_path, value):
    path = bundle / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, indent=1).encode("utf-8")
    path.write_bytes(data)
    return {"artifact_id": value["artifact_id"], "path": rel_path, "sha256": _digest(data)}


def _inventory(bundle):
    return {
        str(path.relative_to(bundle)): path.read_bytes()
        for path in sorted(bundle.rglob("*"))
        if path.is_file()
    }


def _step(disposition="completed", *, domain_outcome=None, operation_id=None, op_ref=None, obs_ref=None):
    return {
        "disposition": disposition,
        "domain_outcome": domain_outcome,
        "problem_type": None,
        "operation_id": operation_id,
        "operation_record": op_ref,
        "observation": obs_ref,
        "reason": None,
    }


# REP-01 literal oracle: expected lines 2-5 (4 units); observed final_references cover 2-3 & 3-4 -> 3/4;
# reads are known empty -> 0/4; retrievals are unavailable -> unknown (denominator 4).
LITERAL_FINAL_COVERAGE = {
    "status": "measured",
    "numerator": 3,
    "denominator": 4,
    "value": 0.75,
    "counts": {},
}
LITERAL_EMPTY_READS = {
    "status": "measured",
    "numerator": 0,
    "denominator": 4,
    "value": 0,
    "counts": {},
}
LITERAL_UNAVAILABLE_RETRIEVAL = {
    "status": "unknown",
    "numerator": None,
    "denominator": 4,
    "value": None,
    "counts": {},
}


def _metric(object_kind, scope, *, metric_id="evidence_coverage", revision="1", evaluator_revision="1"):
    return {
        "metric_id": metric_id,
        "metric_revision": revision,
        "evaluator_id": "deterministic",
        "evaluator_revision": evaluator_revision,
        "basis": "reference",
        "object": object_kind,
        "scope": scope,
        "as_of": None,
    }


def _metric_result(metric, ratio, population, obs_ref):
    return {
        "profile_metric": metric,
        "population": population,
        "unit": "original-line unit",
        "ratio": ratio,
        "judgment": None,
        "limitations": [],
        "observations": [obs_ref],
        "measurement": None,
    }


def write_replay_bundle(root):
    """Build a schema-validated immutable input bundle with literal REP-01 expected scores."""
    root.mkdir()
    manifest, oracle = write_bundle(root)
    # Give document "a" 5 LF-delimited lines so oracle can require lines 2..5 (4 line units).
    doc_a = b"# Instrument rule\nLine 2: limit 12\nLine 3: unit USD\nLine 4: owner QA\nLine 5: active\n"
    (root / "input" / "a.md").write_bytes(doc_a)
    doc_a_sha = _digest(doc_a)
    manifest["documents"][0]["sha256"] = doc_a_sha
    oracle["cases"][0]["expected_lines"] = [{"document_key": "a", "start_line": 2, "end_line": 5}]
    oracle_bytes = json.dumps(oracle, indent=1).encode("utf-8")
    (root / "oracle.json").write_bytes(oracle_bytes)
    manifest["oracle"]["sha256"] = _digest(oracle_bytes)
    manifest_bytes = json.dumps(manifest, indent=1).encode("utf-8")
    (root / "dataset.json").write_bytes(manifest_bytes)

    dataset_ref = {
        "artifact_id": manifest["artifact_id"],
        "path": "dataset.json",
        "sha256": _digest(manifest_bytes),
    }
    oracle_ref = {
        "artifact_id": oracle["artifact_id"],
        "path": "oracle.json",
        "sha256": _digest(oracle_bytes),
    }

    operation = operation_record(OPERATION)
    operation["turns"][0]["run_id"] = RUN_ID
    primitive_validator().validate(operation)
    op_bytes = json.dumps(operation).encode("utf-8")
    op_path = root / "ops" / f"{OPERATION}.json"
    op_path.parent.mkdir(parents=True, exist_ok=True)
    op_path.write_bytes(op_bytes)
    op_ref = {"artifact_id": OPERATION, "path": f"ops/{OPERATION}.json", "sha256": _digest(op_bytes)}

    binding_a = {
        "library_id": LIBRARY,
        "source_id": SOURCE,
        "version": 1,
        "content_sha256": doc_a_sha,
        "document_key": "a",
        "line_count": 5,
        "verification": "verified",
    }
    ref_2_3 = {
        "library_id": LIBRARY,
        "source_id": SOURCE,
        "version": 1,
        "filename": "rule.md",
        "content_sha256": doc_a_sha,
        "start_line": 2,
        "end_line": 3,
    }
    ref_3_4 = ref_2_3 | {"start_line": 3, "end_line": 4}

    observation = sample_observation()
    observation["artifact_id"] = OBS_A
    observation["dataset"] = dataset_ref
    observation["case_id"] = "limit"
    observation["answer"]["question"] = manifest["cases"][0]["question"]
    observation["operation_record"] = op_ref
    observation["source_bindings"] = {"state": "complete", "items": [binding_a]}
    observation["retrievals"] = {"state": "unavailable", "items": None}
    observation["reads"] = {"state": "complete", "items": []}
    observation["answer"]["final_references"] = {"state": "complete", "items": [ref_2_3, ref_3_4]}
    obs_ref = _save(root, f"observations/{OBS_A}.json", observation)

    run_start = {
        "schema_version": 1,
        "artifact_type": "run_start",
        "artifact_id": RUN_START_ID,
        "dataset": dataset_ref,
        "library_id": LIBRARY,
        "product_revision": PRODUCT_REV,
        "revision_provenance": "declared",
        "started_at": STAMP,
        "planned_cases": ["limit", "unknown"],
    }
    run_start_ref = _save(root, "run-start.json", run_start)

    run_manifest = {
        "schema_version": 1,
        "artifact_type": "run_manifest",
        "artifact_id": MANIFEST_RUN_ID,
        "run_start": run_start_ref,
        "dataset": dataset_ref,
        "library_id": LIBRARY,
        "product_revision": PRODUCT_REV,
        "revision_provenance": "declared",
        "started_at": STAMP,
        "ended_at": STAMP,
        "source_bindings": {"state": "complete", "items": [binding_a]},
        "generation": _step("completed", domain_outcome="complete"),
        "index": _step("completed", domain_outcome="current"),
        "cases": [
            {
                "case_id": "limit",
                "search": _step("not_run"),
                "ask": _step(
                    "completed",
                    domain_outcome="grounded",
                    operation_id=OPERATION,
                    op_ref=op_ref,
                    obs_ref=obs_ref,
                ),
            },
            {"case_id": "unknown", "search": _step("not_run"), "ask": _step("not_run")},
        ],
        "limitations": [],
        "imports": [
            {"document_key": "a", "disposition": "completed", "binding": binding_a, "reason": None},
            {"document_key": "b", "disposition": "not_run", "binding": None, "reason": "not needed"},
        ],
    }
    run_manifest_ref = _save(root, "run-manifest.json", run_manifest)

    final_metric = _metric("answer", "case:limit:final_references")
    reads_metric = _metric("retrieval", "case:limit:reads")
    retrieval_metric = _metric("retrieval", "case:limit:retrievals")
    profile = sample_profile() | {"metrics": [final_metric, reads_metric, retrieval_metric]}
    profile_ref = _save(root, "profile.json", profile)

    judgment_set = {
        "schema_version": 1,
        "artifact_type": "judgment_set",
        "artifact_id": JUDGMENT_ID,
        "observation": obs_ref,
        "reviewer": "qa-reviewer",
        "rubric_revision": "rubric-v1",
        "scope": "case:limit",
        "as_of": None,
        "basis": "reference",
        "recorded_at": STAMP,
        "judgments": [
            {
                "unit_kind": "required_claim",
                "unit_id": "limit-is-12",
                "locator": "answer:text",
                "disposition": "supported",
                "evidence": [ref_2_3],
                "rationale": "Answer states limit is 12 with supporting range.",
            }
        ],
    }
    judgment_ref = _save(root, "judgments.json", judgment_set)

    results = [
        _metric_result(final_metric, LITERAL_FINAL_COVERAGE, "case:limit final_references", obs_ref),
        _metric_result(reads_metric, LITERAL_EMPTY_READS, "case:limit reads", obs_ref),
        _metric_result(retrieval_metric, LITERAL_UNAVAILABLE_RETRIEVAL, "case:limit retrievals", obs_ref),
    ]
    report = {
        "schema_version": 1,
        "artifact_type": "evaluation_report",
        "artifact_id": REPORT_ID,
        "created_at": STAMP,
        "manifest": run_manifest_ref,
        "dataset": dataset_ref,
        "oracle": oracle_ref,
        "observations": [obs_ref],
        "profile": profile_ref,
        "judgments": [judgment_ref],
        "replay_of": None,
        "cases": run_manifest["cases"],
        "results": results,
        "limitations": [],
    }
    report_ref = _save(root, "report-a.json", report)

    # Validate the referenced primitive itself, not only the surrounding ArtifactRef.
    stored_operation = json.loads(op_path.read_bytes())
    primitive_validator().validate(stored_operation)
    assert stored_operation == operation
    assert stored_operation["operation_id"] == op_ref["artifact_id"] == observation["operation_id"]
    assert observation["artifact_id"] == observation["subject_id"] == stored_operation["operation_id"]
    assert observation["answer"]["question"] == manifest["cases"][0]["question"]
    assert stored_operation["library_id"] == observation["library_id"] == run_manifest["library_id"]
    assert stored_operation["outcome"] == observation["answer"]["grounding_status"]
    assert _digest(op_path.read_bytes()) == op_ref["sha256"]
    assert observation["operation_record"] == run_manifest["cases"][0]["ask"]["operation_record"] == op_ref

    # Prove every generated input artifact conforms to the integration schema before replay runs.
    validator = _validator()
    for artifact in (observation, run_start, run_manifest, profile, judgment_set, report):
        validator.validate(artifact)

    return obs_ref, profile_ref, judgment_ref, report_ref, results


def test_snapshot_manifest_digest_distinguishes_same_name_article_bytes():
    """CAP-02: two snapshots with different same-named article bytes produce distinct digests."""
    first_articles = [{"filename": "01-rules.md", "content": "# Rules\nLimit is 12.\n"}]
    second_articles = [{"filename": "01-rules.md", "content": "# Rules\nLimit is 25.\n"}]

    def expected(articles):
        manifest = sorted(
            (
                {"filename": a["filename"], "sha256": hashlib.sha256(a["content"].encode()).hexdigest()}
                for a in articles
            ),
            key=lambda row: row["filename"],
        )
        encoded = json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    snap_a = _capture("build_snapshot", first_articles)
    snap_b = _capture("build_snapshot", second_articles)
    assert snap_a["snapshot_sha256"] == expected(first_articles)
    assert snap_b["snapshot_sha256"] == expected(second_articles)
    assert snap_a["snapshot_sha256"] != snap_b["snapshot_sha256"]
    assert [a["content_sha256"] for a in snap_a["articles"]] == [
        hashlib.sha256(first_articles[0]["content"].encode()).hexdigest()
    ]


@pytest.mark.parametrize(
    "env",
    [
        {"LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": "/tmp/cap"},
        {"LORE_LIBRARY_EVALUATION_LIBRARY_ID": LIBRARY},
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": "relative/path",
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": LIBRARY,
        },
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": "/tmp/cap",
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": "not-a-uuid",
        },
    ],
)
def test_partial_or_invalid_capture_config_refuses_startup(env):
    """CAP-03: partial or invalid capture env config must refuse startup explicitly."""
    with pytest.raises(ValueError):
        _capture("capture_config_from_env", env)


def test_capture_config_absent_disables_and_complete_pair_is_scoped(tmp_path):
    """CAP-03: both variables absent disables capture; a complete valid pair names root and library."""
    assert _capture("capture_config_from_env", {}) is None
    config = _capture(
        "capture_config_from_env",
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": str(tmp_path),
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": LIBRARY,
        },
    )
    assert config == {"capture_root": tmp_path, "library_id": LIBRARY}


def test_capture_write_publishes_valid_record_then_refuses_symlink_escape(tmp_path):
    """INT-R01 / CAP-03: schema-valid record succeeds ordinarily; identical record fails on escaping root."""
    validator = _validator()
    root = tmp_path / "capture"
    root.mkdir()
    observation = sample_observation()
    observation["artifact_id"] = OBS_A
    validator.validate(observation)

    # Positive control: ordinary private root accepts the exact schema-valid observation.
    target = _capture("write_observation", root, observation)
    assert target == root / "v1" / LIBRARY / f"{OBS_A}.json"
    assert json.loads(target.read_bytes()) == observation

    # Escaping target with an otherwise identical schema-valid observation.
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "unrelated-sentinel.json"
    sentinel.write_text('{"sentinel": true}', encoding="utf-8")
    escaped_artifact = external / f"{OBS_A}.json"
    assert not escaped_artifact.exists()
    escaping = tmp_path / "escape"
    (escaping / "v1").mkdir(parents=True)
    (escaping / "v1" / LIBRARY).symlink_to(external, target_is_directory=True)

    same_record = observation
    validator.validate(same_record)
    with pytest.raises((ValueError, OSError)):
        _capture("write_observation", escaping, same_record)
    assert not escaped_artifact.exists()
    assert sentinel.read_text(encoding="utf-8") == '{"sentinel": true}'
    assert sorted(external.iterdir()) == [sentinel]

    # Obstructed private root also refuses without disturbing operator-owned files.
    obstructed = tmp_path / "obstructed"
    (obstructed / "v1").mkdir(parents=True)
    blocker = obstructed / "v1" / LIBRARY
    blocker.write_text("operator-owned-file", encoding="utf-8")
    with pytest.raises((ValueError, OSError)):
        _capture("write_observation", obstructed, same_record)
    assert blocker.read_text(encoding="utf-8") == "operator-owned-file"


def test_offline_replay_is_deterministic_and_leaves_inputs_untouched(tmp_path):
    """INT-R02 / REP-01: two replays of a valid bundle reproduce literal scores without mutating inputs."""
    bundle = tmp_path / "bundle"
    obs_ref, profile_ref, judgment_ref, report_ref, literal = write_replay_bundle(bundle)
    before = _inventory(bundle)

    out_b = bundle / "report-b.json"
    out_c = bundle / "report-c.json"
    replay_b = _replay("replay_report", bundle, "report-a.json", out_b)
    replay_c = _replay("replay_report", bundle, "report-a.json", out_c)

    validator = _validator()
    assert out_b.is_file() and out_c.is_file()
    disk_b = json.loads(out_b.read_bytes())
    disk_c = json.loads(out_c.read_bytes())
    validator.validate(disk_b)
    validator.validate(disk_c)

    assert replay_b == disk_b and replay_c == disk_c
    assert replay_b["results"] == literal
    assert replay_c["results"] == literal
    assert [r["ratio"] for r in replay_b["results"]] == [
        LITERAL_FINAL_COVERAGE,
        LITERAL_EMPTY_READS,
        LITERAL_UNAVAILABLE_RETRIEVAL,
    ]
    assert replay_b["replay_of"] == report_ref and replay_c["replay_of"] == report_ref
    assert replay_b["observations"] == [obs_ref] and replay_b["profile"] == profile_ref
    assert replay_b["judgments"] == [judgment_ref]
    assert len({REPORT_ID, replay_b["artifact_id"], replay_c["artifact_id"]}) == 3

    after = _inventory(bundle)
    for rel, raw in before.items():
        assert after[rel] == raw, f"replay mutated input file {rel}"
    assert set(after) - set(before) == {"report-b.json", "report-c.json"}


def test_replay_rejects_missing_report_without_creating_output(tmp_path):
    """INT-R02 / REP-02: a missing report fails explicitly without writing output."""
    bundle = tmp_path / "bundle"
    write_replay_bundle(bundle)
    before = _inventory(bundle)
    with pytest.raises((ValueError, OSError)):
        _replay("replay_report", bundle, "missing-report.json", bundle / "out.json")
    assert _inventory(bundle) == before


def test_replay_rejects_unsupported_scorer_revision_on_valid_bundle(tmp_path):
    """INT-R02 / REP-02: only scorer revision is unsupported on an otherwise valid bundle."""
    bundle = tmp_path / "bundle"
    _, profile_ref, _, _, _ = write_replay_bundle(bundle)
    profile = json.loads((bundle / profile_ref["path"]).read_bytes())
    profile["artifact_id"] = ARTIFACT_C
    profile["metrics"][0]["evaluator_revision"] = "999-unsupported"
    new_profile_ref = _save(bundle, "profile-v999.json", profile)
    report = json.loads((bundle / "report-a.json").read_bytes())
    report["profile"] = new_profile_ref
    _save(bundle, "report-v999.json", report)
    _validator().validate(profile)
    _validator().validate(report)
    before = _inventory(bundle)

    with pytest.raises((ValueError, OSError)):
        _replay("replay_report", bundle, "report-v999.json", bundle / "out.json")
    assert not (bundle / "out.json").exists()
    assert _inventory(bundle) == before


@pytest.mark.parametrize("target", ["observation", "oracle", "profile"])
def test_replay_rejects_wrong_artifact_digest_on_valid_bundle(tmp_path, target):
    """INT-R02 / REP-02: only the targeted artifact digest is wrong on an otherwise valid bundle."""
    bundle = tmp_path / "bundle"
    write_replay_bundle(bundle)
    report = json.loads((bundle / "report-a.json").read_bytes())
    if target == "observation":
        report["observations"][0]["sha256"] = "0" * 64
    elif target == "oracle":
        report["oracle"]["sha256"] = "0" * 64
    else:
        report["profile"]["sha256"] = "0" * 64
    _save(bundle, f"report-bad-{target}.json", report)
    _validator().validate(report)
    before = _inventory(bundle)

    with pytest.raises((ValueError, OSError)):
        _replay("replay_report", bundle, f"report-bad-{target}.json", bundle / "out.json")
    assert not (bundle / "out.json").exists()
    assert _inventory(bundle) == before


def test_replay_rejects_unsafe_artifact_locator_on_valid_bundle(tmp_path):
    """INT-R02 / REP-02: escaping locator is refused without reading or altering external files."""
    bundle = tmp_path / "bundle"
    write_replay_bundle(bundle)
    outside = tmp_path / "outside.json"
    outside.write_text("PRIVATE-OUTSIDE", encoding="utf-8")
    report = json.loads((bundle / "report-a.json").read_bytes())
    report["observations"][0]["path"] = "../outside.json"
    report["observations"][0]["sha256"] = _digest(outside.read_bytes())
    _save(bundle, "report-escape.json", report)
    _validator().validate(report)

    with pytest.raises((ValueError, OSError)):
        _replay("replay_report", bundle, "report-escape.json", bundle / "out.json")
    assert outside.read_text(encoding="utf-8") == "PRIVATE-OUTSIDE"
    assert not (bundle / "out.json").exists()


def test_mismatched_snapshot_oracle_is_withheld_not_scored():
    """RUN-04: ranked relevance oracle for a different Wiki snapshot is withheld as unknown."""
    result = _replay(
        "score_ranked_snapshot",
        observed_snapshot_sha256="a" * 64,
        oracle_snapshot_sha256="b" * 64,
        ranked=["01-rules.md#L1-L2"],
        judgments={"01-rules.md#L1-L2": True},
        k=5,
        complete_population=True,
        observation_state="complete",
    )
    assert result["precision"]["status"] == "unknown"
    assert result["recall"]["status"] == "unknown"


def test_matching_snapshot_ranks_and_unknown_snapshot_never_scores():
    """RUN-04: matching snapshot is scored; unknown observed snapshot cannot be scored."""
    matching = _replay(
        "score_ranked_snapshot",
        observed_snapshot_sha256="a" * 64,
        oracle_snapshot_sha256="a" * 64,
        ranked=["01-rules.md#L1-L2"],
        judgments={"01-rules.md#L1-L2": True, "02-other.md#L1": False},
        k=2,
        complete_population=True,
        observation_state="complete",
    )
    assert matching["precision"]["status"] == "measured"
    assert matching["precision"]["numerator"] == 1 and matching["precision"]["denominator"] == 2
    assert matching["precision"]["value"] == pytest.approx(0.5)
    assert matching["recall"]["status"] == "measured" and matching["recall"]["value"] == pytest.approx(1.0)

    unknown = _replay(
        "score_ranked_snapshot",
        observed_snapshot_sha256=None,
        oracle_snapshot_sha256="a" * 64,
        ranked=["01-rules.md#L1-L2"],
        judgments={"01-rules.md#L1-L2": True},
        k=5,
        complete_population=True,
        observation_state="complete",
    )
    assert unknown["precision"]["status"] == "unknown"
    assert unknown["recall"]["status"] == "unknown"
