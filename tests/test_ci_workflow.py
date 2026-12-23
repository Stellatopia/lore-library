"""CI triggers: change-only tests on PR and main pushes, full suite only by hand."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"


def load_workflow():
    text = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    triggers = data.get("on")
    if triggers is None:
        triggers = data.get(True)  # YAML 1.1 parses the bare key ``on`` as true
    return text, data, triggers


def steps_of(job):
    return {step.get("name"): step for step in job["steps"] if step.get("name")}


def test_the_full_suite_is_only_reachable_by_manual_dispatch():
    text, data, triggers = load_workflow()
    assert set(triggers) == {"pull_request", "push", "workflow_dispatch"}
    assert triggers["pull_request"] is None, "PR must use the default types (synchronize included)"
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["workflow_dispatch"] is None
    assert "schedule" not in triggers

    for job_name in ("verify", "verify-files"):
        steps = steps_of(data["jobs"][job_name])
        full = [step for step in steps.values() if "acceptance" in step.get("name", "")]
        assert len(full) == 1, job_name
        assert full[0]["if"] == "github.event_name == 'workflow_dispatch'"
    assert "feature/library-on-disk" in text and "main" in text
    assert "由人" in text or "manual" in text.lower()


def test_a_pull_request_and_a_main_push_run_only_the_selected_tests():
    _, data, _ = load_workflow()
    for job_name in ("verify", "verify-files"):
        steps = steps_of(data["jobs"][job_name])
        select = steps["Select tests for this change"]
        assert select["if"] == "github.event_name != 'workflow_dispatch'"
        assert "tools/select_tests.py" in select["run"]
        assert "origin/$BASE_REF...HEAD" in select["run"]
        assert "--pr-body-env PR_BODY" in select["run"]
        assert "--list-file" in select["run"]
        assert "$BEFORE_SHA...$AFTER_SHA" in select["run"]
        selected = next(step for name, step in steps.items() if name.startswith("Test the selected"))
        assert selected["if"] == "github.event_name != 'workflow_dispatch'"
        assert "pytest" in selected["run"]
        assert "tests/files" in select["run"] or job_name == "verify"


def test_the_manual_full_run_keeps_the_full_suite_content():
    _, data, _ = load_workflow()
    verify_steps = steps_of(data["jobs"]["verify"])
    full = next(step for name, step in verify_steps.items() if "acceptance" in name)
    assert "'$PWD/tests'" in full["run"]
    assert "unset LORE_LIBRARY_TEST_LLM" in full["run"]
    assert "select_tests.py" not in full["run"]

    files_steps = steps_of(data["jobs"]["verify-files"])
    full_files = next(step for name, step in files_steps.items() if "acceptance" in name)
    assert "tests/files" in full_files["run"]
    assert "select_tests.py" not in full_files["run"]
