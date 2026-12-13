"""Dependent served integration baseline for PR #49 (COR-01/02, CAP-01, RUN-01/02).

Exercises real PostgreSQL, real QMD, and the scripted OpenCode runtime double to verify
execution-time oracle isolation across upload/prompt/tool payloads and library-scoped private
capture. Separated from offline runner/replay controls because full Green requires combined
#46/#48/#49 service state after applicable CP1/CP2 approval.
"""

import json
from importlib import import_module

import pytest
from pipeline import search
from test_evaluation_dataset import write_bundle
from test_evaluation_integration_schema import _validator
from test_f22_answers import indexed

pytestmark = pytest.mark.usefixtures("fresh")

PRODUCT_REV = "91c461ed7a55c6d6659279bcc03f542318b5069e"
ORACLE_SENTINELS = ("PRIVATE-ORACLE-SENTINEL", "Limit is 12, not 25", "expected_outcome", "required_claims")


def _runner(name, *args, **kwargs):
    return getattr(import_module("lore_library.evaluation.runner"), name)(*args, **kwargs)


def test_served_benchmark_journey_isolates_oracle_and_captures_observations(rigs, fake, qmd_bin, tmp_path):
    """INT-R03 / RUN-01 / RUN-02: real PG/QMD + scripted model never sees oracle sentinels."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    write_bundle(bundle)
    assert "PRIVATE-ORACLE-SENTINEL" in (bundle / "oracle.json").read_text(encoding="utf-8")
    assert "PRIVATE-ORACLE-SENTINEL" not in (bundle / "dataset.json").read_text(encoding="utf-8")

    cap_root = tmp_path / "capture"
    cap_root.mkdir()
    rig = rigs("eval-served-runner", qmd=qmd_bin)
    eval_lib = rig.library()["id"]
    other_lib = rig.library()["id"]
    rig.service.env_overrides.update(
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": str(cap_root),
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": eval_lib,
        }
    )
    rig.restart()

    fake.script("wiki-plan", [{"call": ["GET", "/inputs"]}])
    result = _runner(
        "run_benchmark",
        bundle=bundle,
        endpoint=rig.service.base_url,
        library_id=eval_lib,
        capture_root=cap_root,
        out_dir=bundle / "run-out",
        product_revision=PRODUCT_REV,
        execute=True,
        request_fn=None,
    )
    _validator().validate(result)
    assert not (cap_root / "v1" / other_lib).exists()
    assert list((cap_root / "v1" / eval_lib).glob("*.json"))

    # Inspect every actual scripted-model prompt, argv, environment, and tool payload.
    obs_files = sorted((fake.root / "obs").glob("*.json"))
    assert obs_files
    for path in obs_files:
        recorded = path.read_text(encoding="utf-8")
        for sentinel in ORACLE_SENTINELS:
            assert sentinel not in recorded, f"oracle sentinel {sentinel!r} leaked into model run"


def test_served_search_capture_is_library_scoped_with_header_correlation(rigs, fake, qmd_bin, tmp_path):
    """CAP-01 / CAP-03: direct search emits observation header only for the configured library."""
    cap_root = tmp_path / "capture"
    cap_root.mkdir()
    rig = rigs("eval-served-capture", qmd=qmd_bin)
    eval_lib, _ = indexed(rig, fake)
    other_lib, _ = indexed(rig, fake)
    eval_id = eval_lib["id"]
    other_id = other_lib["id"]
    rig.service.env_overrides.update(
        {
            "LORE_LIBRARY_EVALUATION_CAPTURE_ROOT": str(cap_root),
            "LORE_LIBRARY_EVALUATION_LIBRARY_ID": eval_id,
        }
    )
    rig.restart()

    other_resp = search(rig, other_id, "limit")
    assert other_resp.status_code == 200
    assert "x-lorelibrary-observation-id" not in {k.lower() for k in other_resp.headers}
    assert not (cap_root / "v1" / other_id).exists()

    eval_resp = search(rig, eval_id, "limit")
    assert eval_resp.status_code == 200
    obs_id = eval_resp.headers.get("X-LoreLibrary-Observation-Id")
    assert obs_id, "configured evaluation library search must emit X-LoreLibrary-Observation-Id"
    obs_path = cap_root / "v1" / eval_id / f"{obs_id}.json"
    assert obs_path.is_file()
    observation = json.loads(obs_path.read_text(encoding="utf-8"))
    _validator().validate(observation)
    assert observation["library_id"] == eval_id and observation["subject_kind"] == "search"
