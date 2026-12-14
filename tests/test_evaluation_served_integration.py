"""Dependent served integration baseline for PR #49 (COR-01/02, CAP-01, RUN-01/02).

Exercises real PostgreSQL, real QMD, and the scripted OpenCode runtime double to verify
execution-time oracle isolation across upload/prompt/tool payloads and library-scoped private
capture. Separated from offline runner/replay controls because full Green requires combined
#46/#48/#49 service state after applicable CP1/CP2 approval.
"""

import hashlib
import json
from importlib import import_module
from urllib.parse import urlsplit

import pytest
from pipeline import (
    answer_step,
    article,
    article_step,
    cite,
    plan_step,
    read_step,
    ref,
    rig_sources,
    search,
    search_step,
    topic,
    wiki,
)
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
    manifest, _ = write_bundle(bundle)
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

    transport_calls = []
    prefix = rig.url(eval_lib)
    expected = {item["key"]: item["sha256"] for item in manifest["documents"]}

    def request(method, path, **kwargs):
        # Use the real loopback service; script the model only after actual upload identities exist.
        transport_calls.append((method, path, kwargs))
        if urlsplit(path).path == prefix + "/wiki/generate" and method == "POST":
            sources = rig_sources(rig, eval_lib)
            by_hash = {source["sha256"]: source for source in sources}
            assert len(sources) == len(by_hash) == 2
            first, second = by_hash[expected["a"]], by_hash[expected["b"]]
            assert first["id"] != second["id"] and first["filename"] == second["filename"] == "rule.md"
            fake.script("wiki-plan", plan_step(topic("rules", [first, second])))
            fake.script(
                "wiki-01-rules",
                article_step("01-rules.md", article("Rules", cite(first, 2), cite(second, 2))),
            )
            fake.script(
                "ask",
                [*search_step("limit"), *read_step(ref(first, 2)), *answer_step("Limit: 12.", ref(first, 2))],
                [*search_step("factory location"), *answer_step("Insufficient evidence.")],
            )
        response = rig.c.request(method, path, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = None
        return {
            "status": response.status_code,
            "json": body,
            "headers": dict(response.headers),
            "content": response.content,
            "text": response.text,
        }

    result = _runner(
        "run_benchmark",
        bundle=bundle,
        endpoint=rig.service.base_url,
        library_id=eval_lib,
        capture_root=cap_root,
        out_dir=bundle / "run-out",
        product_revision=PRODUCT_REV,
        execute=True,
        request_fn=request,
    )
    validator = _validator()
    validator.validate(result)
    assert result["artifact_type"] == "run_manifest" and result["library_id"] == eval_lib
    assert [(item["document_key"], item["disposition"]) for item in result["imports"]] == [
        ("a", "completed"),
        ("b", "completed"),
    ]
    bindings = {item["document_key"]: item["binding"] for item in result["imports"]}
    assert {key: value["content_sha256"] for key, value in bindings.items()} == expected
    assert bindings["a"]["source_id"] != bindings["b"]["source_id"]
    assert result["generation"]["disposition"] == "completed"
    assert result["generation"]["domain_outcome"] == "complete"
    assert result["index"]["disposition"] == "completed"
    assert result["index"]["domain_outcome"] == "current"
    cases = result["cases"]
    assert [case["case_id"] for case in cases] == ["limit", "unknown"]
    assert [case["search"]["disposition"] for case in cases] == ["completed", "completed"]
    assert [case["ask"]["disposition"] for case in cases] == ["completed", "completed"]
    assert [case["ask"]["domain_outcome"] for case in cases] == ["grounded", "insufficient_evidence"]

    # Inspect the actual generated article and each exact capture linked from the manifest.
    assert set(wiki(rig, eval_lib)) == {"01-rules.md"}
    assert len(rig_sources(rig, eval_lib)) == 2 and rig_sources(rig, other_lib) == []
    assert wiki(rig, other_lib) == {}
    assert not (cap_root / "v1" / other_lib).exists()
    linked_steps = [result["generation"], *(case[kind] for case in cases for kind in ("search", "ask"))]
    observation_ids = set()
    for step in linked_steps:
        locator = step["observation"]
        assert locator is not None
        obs_id = locator["artifact_id"]
        assert obs_id not in observation_ids
        observation_ids.add(obs_id)
        captured = cap_root / "v1" / eval_lib / f"{obs_id}.json"
        raw = captured.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == locator["sha256"]
        copied = bundle / locator["path"]
        assert copied.read_bytes() == raw
        observation = json.loads(raw)
        validator.validate(observation)
        assert observation["library_id"] == eval_lib and observation["artifact_id"] == obs_id
        assert observation["dataset"] is None and observation["case_id"] is None
    assert len(observation_ids) == 5

    # The captured evidence is the actual one, bound to the operation and its run (CAP-01/02, COR-01).
    def captured(step):
        return json.loads(
            (cap_root / "v1" / eval_lib / f"{step['observation']['artifact_id']}.json").read_bytes()
        )

    publication = captured(result["generation"])
    assert publication["subject_kind"] == "wiki"
    assert publication["published_snapshot_sha256"] == publication["snapshots"]["items"][0]["snapshot_sha256"]
    cited = {binding["source_id"] for binding in publication["source_bindings"]["items"]}
    assert cited == {bindings["a"]["source_id"], bindings["b"]["source_id"]}
    assert all(
        b["document_key"] is None and b["line_count"] >= 1 for b in publication["source_bindings"]["items"]
    )
    for step in (cases[0]["ask"], cases[1]["ask"]):
        ask_observation = captured(step)
        assert (
            ask_observation["subject_kind"] == "ask"
            and ask_observation["operation_id"] == step["operation_id"]
        )
        # The record the observation cites is digest-bound to the one resolvable inside the bundle.
        assert ask_observation["operation_record"]["sha256"] == step["operation_record"]["sha256"]
        record = json.loads((bundle / step["operation_record"]["path"]).read_bytes())
        assert record["operation_id"] == step["operation_id"] and record["kind"] == "ask"
        assert all(
            read["run_id"] == record["turns"][-1]["run_id"] for read in ask_observation["reads"]["items"]
        )
        assert all(
            r["run_id"] == record["turns"][-1]["run_id"] for r in ask_observation["retrievals"]["items"]
        )
    grounded = captured(cases[0]["ask"])
    assert [read["source_ref"]["start_line"] for read in grounded["reads"]["items"]] == [2]
    assert (
        grounded["answer"]["grounding_status"] == "grounded"
        and grounded["answer"]["final_references"]["items"]
    )
    assert [item["verification"] for item in grounded["attempted_references"]["items"]] == ["verified"]
    retrieval = grounded["retrievals"]["items"][0]
    assert retrieval["query"] == "limit"
    for hit in retrieval["hits"]["items"]:
        assert hit["unit_id"].startswith(f"{retrieval['snapshot_sha256']}:01-rules.md:")
    abstained = captured(cases[1]["ask"])
    assert abstained["answer"]["grounding_status"] == "insufficient_evidence"
    assert abstained["reads"]["items"] == [] and abstained["answer"]["final_references"]["items"] == []
    assert result["generation"]["operation_record"] and all(case["ask"]["operation_record"] for case in cases)

    assert fake.titles().count("ask") == 2
    assert fake.titles().count("wiki-plan") == 1
    assert len([title for title in fake.titles() if title.startswith("wiki-01-rules")]) == 1
    assert any(call["status"] == 200 for call in fake.calls("/resolve"))
    for _, _, kwargs in transport_calls:
        for sentinel in ORACLE_SENTINELS:
            assert sentinel not in json.dumps(kwargs, default=str)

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
