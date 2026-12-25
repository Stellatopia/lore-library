"""CI triggers and candidate binding: selected tests for changes, full suite for the candidate."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
SCRIPT = ROOT / "tools/acceptance_candidate.py"
REPOSITORY = "Stellatopia/lore-library"
GITHUB_URL = f"https://github.com/{REPOSITORY}.git"
PR_NUMBER = 7
GIT = [
    "git",
    "-c",
    "user.name=Acceptance Test",
    "-c",
    "user.email=acceptance@example.invalid",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "init.defaultBranch=main",
]
SOURCE_IF = "(github.head_ref == 'feature/library-on-disk' || github.head_ref == 'feature/knowledge-network')"
FULL_IF = (
    "github.event_name == 'workflow_dispatch' || "
    "(github.event_name == 'pull_request' && github.base_ref == 'main' && "
    f"{SOURCE_IF} && "
    "github.event.pull_request.head.repo.full_name == github.repository && "
    "github.event.pull_request.base.repo.full_name == github.repository)"
)
FULL_TEST_IF = f"steps.verify_candidate.outcome == 'success' && ({FULL_IF})"
SELECTED_IF = (
    "github.event_name != 'workflow_dispatch' && "
    "!(github.event_name == 'pull_request' && github.base_ref == 'main' && "
    f"{SOURCE_IF} && "
    "github.event.pull_request.head.repo.full_name == github.repository && "
    "github.event.pull_request.base.repo.full_name == github.repository)"
)


def normalize(expression):
    return " ".join(expression.split())


def load_workflow():
    text = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    triggers = data.get("on")
    if triggers is None:
        triggers = data.get(True)  # YAML 1.1 parses the bare key ``on`` as true
    return text, data, triggers


def steps_of(job):
    return {step.get("name"): step for step in job["steps"] if step.get("name")}


def step_index(job, name):
    return next(index for index, step in enumerate(job["steps"]) if step.get("name") == name)


def full_step(steps, *, files_job):
    prefix = "Test the full files storage" if files_job else "Test the full suite"
    matching = [step for name, step in steps.items() if name.startswith(prefix)]
    assert len(matching) == 1
    return matching[0]


def evaluates(
    condition,
    *,
    event_name,
    base_ref=None,
    head_ref=None,
    head_repo=REPOSITORY,
    base_repo=REPOSITORY,
    verify_ok=True,
):
    expression = condition
    expression = expression.replace("steps.verify_candidate.outcome == 'success'", repr(verify_ok))
    expression = expression.replace("github.event.pull_request.head.repo.full_name", repr(head_repo))
    expression = expression.replace("github.event.pull_request.base.repo.full_name", repr(base_repo))
    expression = expression.replace("github.event_name", repr(event_name))
    expression = expression.replace("github.base_ref", repr(base_ref))
    expression = expression.replace("github.head_ref", repr(head_ref))
    expression = expression.replace("github.repository", repr(REPOSITORY))
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression)
    return bool(eval(expression, {"__builtins__": {}}, {}))


def test_the_full_suite_is_only_reachable_by_manual_dispatch_or_a_main_targeted_pull_request():
    text, data, triggers = load_workflow()
    assert set(triggers) == {"pull_request", "push", "workflow_dispatch"}
    assert triggers["pull_request"] is None, "PR must use the default types (synchronize included)"
    assert triggers["push"] == {"branches": ["main"]}
    assert "schedule" not in triggers
    dispatch = triggers["workflow_dispatch"]
    assert set(dispatch["inputs"]) == {"pr_number", "source_sha", "target_sha"}
    for name, spec in dispatch["inputs"].items():
        assert spec["required"] is True, name
        assert spec["type"] == "string", name
        assert spec["description"], name
    assert data["permissions"] == {"contents": "read"}

    for job_name in ("verify", "verify-files"):
        job = data["jobs"][job_name]
        files_job = job_name == "verify-files"
        full = full_step(steps_of(job), files_job=files_job)
        assert normalize(full["if"]) == normalize(FULL_TEST_IF), job_name
        verify = steps_of(job)["Verify acceptance candidate"]
        recheck = steps_of(job)["Recheck acceptance candidate"]
        assert verify.get("id") == "verify_candidate", job_name
        assert normalize(verify["if"]) == normalize(FULL_IF), job_name
        assert normalize(recheck["if"]) == normalize(FULL_TEST_IF), job_name
    assert "feature/library-on-disk" in text and "feature/knowledge-network" in text and "main" in text
    assert "由人" in text or "manual" in text.lower()


def test_a_pull_request_and_a_main_push_run_only_the_selected_tests():
    _, data, _ = load_workflow()
    for job_name in ("verify", "verify-files"):
        steps = steps_of(data["jobs"][job_name])
        select = steps["Select tests for this change"]
        assert normalize(select["if"]) == normalize(SELECTED_IF)
        assert "tools/select_tests.py" in select["run"]
        assert "origin/$BASE_REF...HEAD" in select["run"]
        assert "--pr-body-env PR_BODY" in select["run"]
        assert "--list-file" in select["run"]
        assert "$BEFORE_SHA...$AFTER_SHA" in select["run"]
        selected = next(step for name, step in steps.items() if name.startswith("Test the selected"))
        assert normalize(selected["if"]) == normalize(SELECTED_IF)
        assert "pytest" in selected["run"]
        assert "tests/files" in select["run"] or job_name == "verify"


@pytest.mark.parametrize(
    ("event_name", "base_ref", "head_ref", "head_repo", "base_repo", "full"),
    [
        pytest.param("workflow_dispatch", None, None, REPOSITORY, REPOSITORY, True, id="manual-dispatch"),
        pytest.param(
            "pull_request",
            "main",
            "feature/library-on-disk",
            REPOSITORY,
            REPOSITORY,
            True,
            id="designated-phase-one-pull-request",
        ),
        pytest.param(
            "pull_request",
            "main",
            "feature/knowledge-network",
            REPOSITORY,
            REPOSITORY,
            True,
            id="designated-phase-two-pull-request",
        ),
        pytest.param(
            "pull_request",
            "main",
            "minion/253-topic",
            REPOSITORY,
            REPOSITORY,
            False,
            id="main-targeted-other-branch",
        ),
        pytest.param(
            "pull_request",
            "main",
            "feature/not-a-release-candidate",
            REPOSITORY,
            REPOSITORY,
            False,
            id="unauthorized-main-targeted-branch",
        ),
        pytest.param(
            "pull_request",
            "feature/library-on-disk",
            "feature/library-on-disk",
            REPOSITORY,
            REPOSITORY,
            False,
            id="ordinary-pull-request",
        ),
        pytest.param(
            "pull_request",
            "feature/library-on-disk",
            "feature/knowledge-network",
            REPOSITORY,
            REPOSITORY,
            False,
            id="phase-two-into-phase-one-pull-request",
        ),
        pytest.param(
            "pull_request",
            "main",
            "feature/library-on-disk",
            "SomeoneElse/lore-library",
            REPOSITORY,
            False,
            id="fork-pull-request",
        ),
        pytest.param(
            "pull_request",
            "main",
            "feature/knowledge-network",
            "SomeoneElse/lore-library",
            REPOSITORY,
            False,
            id="fork-phase-two-pull-request",
        ),
        pytest.param(
            "pull_request",
            "main",
            "feature/library-on-disk",
            REPOSITORY,
            "Other/lore-library",
            False,
            id="wrong-base",
        ),
        pytest.param("push", "main", None, REPOSITORY, REPOSITORY, False, id="main-push"),
        pytest.param("push", None, None, REPOSITORY, REPOSITORY, False, id="push-without-base-ref"),
        pytest.param(
            "pull_request", None, "feature/library-on-disk", REPOSITORY, REPOSITORY, False, id="no-base-ref"
        ),
    ],
)
def test_only_manual_dispatch_and_the_designated_pull_request_run_the_full_suite(
    event_name, base_ref, head_ref, head_repo, base_repo, full
):
    _, data, _ = load_workflow()
    for job_name in ("verify", "verify-files"):
        job = data["jobs"][job_name]
        steps = steps_of(job)
        full_test = full_step(steps, files_job=job_name == "verify-files")
        assert (
            evaluates(
                full_test["if"],
                event_name=event_name,
                base_ref=base_ref,
                head_ref=head_ref,
                head_repo=head_repo,
                base_repo=base_repo,
            )
            is full
        )
        selected = next(step for name, step in steps.items() if name.startswith("Test the selected"))
        assert evaluates(
            selected["if"],
            event_name=event_name,
            base_ref=base_ref,
            head_ref=head_ref,
            head_repo=head_repo,
            base_repo=base_repo,
        ) is (not full)
        select = steps["Select tests for this change"]
        assert evaluates(
            select["if"],
            event_name=event_name,
            base_ref=base_ref,
            head_ref=head_ref,
            head_repo=head_repo,
            base_repo=base_repo,
        ) is (not full)


@pytest.mark.parametrize(
    ("event_name", "base_ref", "head_ref"),
    [
        ("workflow_dispatch", None, None),
        ("pull_request", "main", "feature/library-on-disk"),
        ("pull_request", "main", "feature/knowledge-network"),
    ],
)
def test_a_failed_candidate_verification_never_triggers_the_full_suite(event_name, base_ref, head_ref):
    _, data, _ = load_workflow()
    for job_name in ("verify", "verify-files"):
        steps = steps_of(data["jobs"][job_name])
        for name in (
            "Test the full files storage" if job_name == "verify-files" else "Test the full suite",
            "Recheck acceptance candidate",
        ):
            step = next(value for key, value in steps.items() if key.startswith(name))
            assert (
                evaluates(
                    step["if"],
                    event_name=event_name,
                    base_ref=base_ref,
                    head_ref=head_ref,
                    verify_ok=False,
                )
                is False
            )


def test_candidate_verification_wraps_the_full_suite_in_both_jobs():
    _, data, _ = load_workflow()
    for job_name in ("verify", "verify-files"):
        job = data["jobs"][job_name]
        steps = steps_of(job)
        verify = steps["Verify acceptance candidate"]
        recheck = steps["Recheck acceptance candidate"]
        prefix = "Test the full files storage" if job_name == "verify-files" else "Test the full suite"
        full_name = next(name for name, step in steps.items() if name.startswith(prefix))
        assert verify.get("id") == "verify_candidate"
        assert normalize(verify["if"]) == normalize(FULL_IF)
        assert normalize(recheck["if"]) == normalize(FULL_TEST_IF)
        assert verify["run"] == "uv run python tools/acceptance_candidate.py verify-ci"
        assert recheck["run"] == "uv run python tools/acceptance_candidate.py verify-ci"
        for step in (verify, recheck):
            for key in (
                "GITHUB_EVENT_NAME",
                "GITHUB_REPOSITORY",
                "CANDIDATE_PR",
                "CANDIDATE_SOURCE_SHA",
                "CANDIDATE_TARGET_SHA",
                "CANDIDATE_HEAD_REF",
                "CANDIDATE_BASE_REF",
                "CANDIDATE_HEAD_REPO",
                "CANDIDATE_BASE_REPO",
                "CANDIDATE_STATE",
            ):
                assert key in step["env"], (job_name, key)
            assert "github.event.pull_request.head.sha" in step["env"]["CANDIDATE_SOURCE_SHA"]
            assert "inputs.source_sha" in step["env"]["CANDIDATE_SOURCE_SHA"]
            assert "github.event.pull_request.base.sha" in step["env"]["CANDIDATE_TARGET_SHA"]
            assert "inputs.target_sha" in step["env"]["CANDIDATE_TARGET_SHA"]
        assert step_index(job, "Verify acceptance candidate") < step_index(job, full_name)
        assert step_index(job, full_name) < step_index(job, "Recheck acceptance candidate")
        checkout = steps["Check out the specified candidate merge"]
        assert checkout["if"] == "github.event_name == 'workflow_dispatch'"
        assert checkout["env"]["CANDIDATE_PR"] == "${{ inputs.pr_number }}"
        assert "refs/pull/$CANDIDATE_PR/merge" in checkout["run"]
        assert "git" in checkout["run"] and "checkout --detach FETCH_HEAD" in checkout["run"]
        assert "case \"$CANDIDATE_PR\" in ''|*[!0-9]*)" in checkout["run"]


def test_the_manual_full_run_keeps_the_full_suite_content():
    _, data, _ = load_workflow()
    verify_steps = steps_of(data["jobs"]["verify"])
    full = full_step(verify_steps, files_job=False)
    assert "'$PWD/tests'" in full["run"]
    assert "unset LORE_LIBRARY_TEST_LLM" in full["run"]
    assert "select_tests.py" not in full["run"]

    files_steps = steps_of(data["jobs"]["verify-files"])
    full_files = full_step(files_steps, files_job=True)
    assert "tests/files" in full_files["run"]
    assert "select_tests.py" not in full_files["run"]


def git(repo, *args, check=True):
    return subprocess.run([*GIT, "-C", str(repo), *args], check=check, capture_output=True, text=True)


def build_ci_repo(tmp_path, source_branch):
    origin = tmp_path / "origin.git"
    subprocess.run([*GIT, "init", "--bare", "-q", str(origin)], check=True, capture_output=True, text=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run([*GIT, "-C", str(seed), "init", "-q"], check=True, capture_output=True, text=True)
    (seed / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "baseline")
    target = git(seed, "rev-parse", "HEAD").stdout.strip()
    git(seed, "checkout", "-qb", source_branch)
    (seed / "tools").mkdir()
    (seed / "tools" / "__init__.py").write_text("", encoding="utf-8")
    (seed / "tools" / "acceptance_candidate.py").write_text(
        SCRIPT.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (seed / "feature.txt").write_text("feature\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "candidate helper and feature")
    source = git(seed, "rev-parse", "HEAD").stdout.strip()
    git(seed, "push", "-q", str(origin), "main")
    git(seed, "push", "-q", str(origin), source_branch)
    git(seed, "push", "-q", str(origin), f"{source}:refs/pull/{PR_NUMBER}/head")
    git(seed, "checkout", "-q", "main")
    git(seed, "merge", "-q", "--no-ff", "--no-edit", source_branch)
    merge_head = git(seed, "rev-parse", "HEAD").stdout.strip()
    git(seed, "push", "-q", str(origin), f"{merge_head}:refs/pull/{PR_NUMBER}/merge")

    repo = tmp_path / "repo"
    subprocess.run([*GIT, "clone", "-q", str(origin), str(repo)], check=True, capture_output=True, text=True)
    for key, value in (
        ("user.name", "Acceptance Test"),
        ("user.email", "acceptance@example.invalid"),
        ("commit.gpgsign", "false"),
    ):
        git(repo, "config", key, value)
    git(repo, "remote", "set-url", "origin", GITHUB_URL)
    git(repo, "config", f"url.{origin}.insteadOf", GITHUB_URL)
    git(repo, "fetch", "-q", "origin", f"refs/pull/{PR_NUMBER}/merge")
    git(repo, "checkout", "-q", "--detach", merge_head)
    return SimpleNamespace(
        tmp=tmp_path,
        repo=repo,
        origin=origin,
        source_branch=source_branch,
        source=source,
        target=target,
        merge_head=merge_head,
    )


@pytest.fixture
def ci_repo(tmp_path):
    return build_ci_repo(tmp_path, "feature/library-on-disk")


@pytest.fixture
def ci_repo_phase2(tmp_path):
    return build_ci_repo(tmp_path, "feature/knowledge-network")


def ci_env(setup, **overrides):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_", "GITHUB_", "CANDIDATE_"))
    }
    env.update(
        {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REPOSITORY": REPOSITORY,
            "CANDIDATE_PR": str(PR_NUMBER),
            "CANDIDATE_SOURCE_SHA": setup.source,
            "CANDIDATE_TARGET_SHA": setup.target,
            "CANDIDATE_HEAD_REF": setup.source_branch,
            "CANDIDATE_BASE_REF": "main",
            "CANDIDATE_HEAD_REPO": REPOSITORY,
            "CANDIDATE_BASE_REPO": REPOSITORY,
            "CANDIDATE_STATE": "open",
        }
    )
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def dispatch_nulls():
    return {
        key: None
        for key in (
            "CANDIDATE_HEAD_REF",
            "CANDIDATE_BASE_REF",
            "CANDIDATE_HEAD_REPO",
            "CANDIDATE_BASE_REPO",
            "CANDIDATE_STATE",
        )
    }


def run_ci(setup, env):
    return subprocess.run(
        [sys.executable, str(setup.repo / "tools/acceptance_candidate.py"), "verify-ci"],
        cwd=setup.repo,
        env=env,
        capture_output=True,
        text=True,
    )


def test_a_normal_designated_candidate_passes_ci_verification(ci_repo):
    result = run_ci(ci_repo, ci_env(ci_repo))

    assert result.returncode == 0, result.stderr
    assert f"候选绑定: PR #{PR_NUMBER}" in result.stdout
    assert f"源 feature/library-on-disk {ci_repo.source}" in result.stdout
    assert f"目标 main {ci_repo.target}" in result.stdout
    assert f"合并提交 {ci_repo.merge_head}" in result.stdout
    assert "工作区干净" in result.stdout
    assert "版本: Python " in result.stdout and "git version " in result.stdout


@pytest.mark.parametrize("event_name", ["pull_request", "workflow_dispatch"])
def test_the_phase_two_candidate_passes_ci_verification(ci_repo_phase2, event_name):
    overrides = {"GITHUB_EVENT_NAME": event_name}
    if event_name == "workflow_dispatch":
        overrides.update(dispatch_nulls())
    result = run_ci(ci_repo_phase2, ci_env(ci_repo_phase2, **overrides))

    assert result.returncode == 0, result.stderr
    assert f"候选绑定: PR #{PR_NUMBER}" in result.stdout
    assert f"源 feature/knowledge-network {ci_repo_phase2.source}" in result.stdout
    assert f"目标 main {ci_repo_phase2.target}" in result.stdout
    assert f"合并提交 {ci_repo_phase2.merge_head}" in result.stdout
    assert "feature/library-on-disk" not in result.stdout


@pytest.mark.parametrize("event_name", ["pull_request", "workflow_dispatch"])
def test_a_manual_dispatch_uses_the_same_verified_candidate(ci_repo, event_name):
    overrides = {
        "GITHUB_EVENT_NAME": event_name,
    }
    if event_name == "workflow_dispatch":
        overrides.update(
            {
                "CANDIDATE_HEAD_REF": None,
                "CANDIDATE_BASE_REF": None,
                "CANDIDATE_HEAD_REPO": None,
                "CANDIDATE_BASE_REPO": None,
                "CANDIDATE_STATE": None,
            }
        )
    result = run_ci(ci_repo, ci_env(ci_repo, **overrides))

    assert result.returncode == 0, result.stderr
    assert f"合并提交 {ci_repo.merge_head}" in result.stdout


@pytest.mark.parametrize(
    "overrides",
    [
        {"CANDIDATE_HEAD_REF": "minion/other"},
        {"CANDIDATE_HEAD_REF": "feature/not-a-release-candidate"},
        {"CANDIDATE_HEAD_REF": "feature/knowledge-network"},
        {"CANDIDATE_BASE_REF": "feature/library-on-disk"},
        {"CANDIDATE_HEAD_REPO": "SomeoneElse/lore-library"},
        {"CANDIDATE_BASE_REPO": "Other/lore-library"},
        {"CANDIDATE_STATE": "closed"},
        {"CANDIDATE_PR": str(PR_NUMBER + 1)},
        {"CANDIDATE_SOURCE_SHA": "0" * 40},
        {"CANDIDATE_TARGET_SHA": "0" * 40},
        {"GITHUB_EVENT_NAME": "push"},
        {"GITHUB_REPOSITORY": "Other/lore-library"},
    ],
)
def test_a_wrong_pr_or_sha_is_refused_in_ci(ci_repo, overrides):
    result = run_ci(ci_repo, ci_env(ci_repo, **overrides))

    assert result.returncode == 1
    assert "候选校验失败" in result.stderr


@pytest.mark.parametrize("event_name", ["pull_request", "workflow_dispatch"])
def test_a_dirty_checkout_is_refused_in_ci(ci_repo, event_name):
    overrides = {"GITHUB_EVENT_NAME": event_name}
    if event_name == "workflow_dispatch":
        overrides.update(dispatch_nulls())
    (ci_repo.repo / "untracked.txt").write_text("dirty\n", encoding="utf-8")

    result = run_ci(ci_repo, ci_env(ci_repo, **overrides))

    assert result.returncode == 1
    assert "候选校验失败" in result.stderr


@pytest.mark.parametrize("event_name", ["pull_request", "workflow_dispatch"])
def test_an_arbitrary_ref_with_the_same_merge_tree_is_refused(ci_repo, event_name):
    tree = git(ci_repo.repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    other = subprocess.run(
        [
            *GIT,
            "-C",
            str(ci_repo.repo),
            "commit-tree",
            tree,
            "-p",
            ci_repo.target,
            "-p",
            ci_repo.source,
            "-m",
            "arbitrary ref with the same merge result",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    git(ci_repo.repo, "checkout", "-q", "--detach", other)
    overrides = {"GITHUB_EVENT_NAME": event_name}
    if event_name == "workflow_dispatch":
        overrides.update(dispatch_nulls())

    result = run_ci(ci_repo, ci_env(ci_repo, **overrides))

    assert result.returncode == 1
    assert "实际合并结果" in result.stderr


def test_a_merge_commit_with_a_fake_tree_is_refused_in_ci(ci_repo):
    git(ci_repo.repo, "checkout", "-q", "--detach", ci_repo.merge_head)
    (ci_repo.repo / "extra.txt").write_text("not in the actual merge\n", encoding="utf-8")
    git(ci_repo.repo, "add", "extra.txt")
    git(ci_repo.repo, "commit", "-q", "--amend", "--no-edit")
    fake = git(ci_repo.repo, "rev-parse", "HEAD").stdout.strip()
    git(ci_repo.repo, "push", "-q", "--force", "origin", f"{fake}:refs/pull/{PR_NUMBER}/merge")

    result = run_ci(ci_repo, ci_env(ci_repo))

    assert result.returncode == 1
    assert "临时合并结果" in result.stderr


@pytest.mark.parametrize("missing", ["CANDIDATE_PR", "CANDIDATE_SOURCE_SHA", "CANDIDATE_TARGET_SHA"])
def test_missing_manual_dispatch_inputs_are_refused(ci_repo, missing):
    env = ci_env(
        ci_repo,
        GITHUB_EVENT_NAME="workflow_dispatch",
        CANDIDATE_HEAD_REF=None,
        CANDIDATE_BASE_REF=None,
        CANDIDATE_HEAD_REPO=None,
        CANDIDATE_BASE_REPO=None,
        CANDIDATE_STATE=None,
        **{missing: None},
    )

    result = run_ci(ci_repo, env)

    assert result.returncode == 1
    assert "候选校验失败" in result.stderr


@pytest.mark.parametrize(
    "overrides",
    [
        {"CANDIDATE_PR": "abc"},
        {"CANDIDATE_PR": "0"},
        {"CANDIDATE_SOURCE_SHA": "short"},
        {"CANDIDATE_TARGET_SHA": "0" * 40},
        {"CANDIDATE_HEAD_REF": "feature/not-a-release-candidate"},
        {"CANDIDATE_HEAD_REF": "feature/knowledge-network"},
    ],
)
def test_invalid_manual_dispatch_parameters_are_refused(ci_repo, overrides):
    env = ci_env(ci_repo, GITHUB_EVENT_NAME="workflow_dispatch", **overrides)

    result = run_ci(ci_repo, env)

    assert result.returncode == 1
    assert "候选校验失败" in result.stderr


def test_a_change_after_a_passing_verification_is_detected(ci_repo):
    env = ci_env(ci_repo)
    assert run_ci(ci_repo, env).returncode == 0

    (ci_repo.repo / "dirty.txt").write_text("changed\n", encoding="utf-8")
    dirty = run_ci(ci_repo, env)
    assert dirty.returncode == 1
    assert "候选校验失败" in dirty.stderr

    (ci_repo.repo / "dirty.txt").unlink()
    git(ci_repo.repo, "checkout", "-q", "--detach", ci_repo.merge_head)
    assert run_ci(ci_repo, env).returncode == 0
    git(ci_repo.origin, "update-ref", "refs/heads/main", ci_repo.source)
    moved_result = run_ci(ci_repo, env)
    assert moved_result.returncode == 1
    assert "refs/heads/main" in moved_result.stderr


def test_verify_ci_rejects_unknown_arguments(ci_repo):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "unexpected"],
        cwd=ci_repo.repo,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "用法" in result.stderr


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"https://github.com/{REPOSITORY}.git", REPOSITORY),
        (f"https://github.com/{REPOSITORY}", REPOSITORY),
        (f"git@github.com:{REPOSITORY}.git", REPOSITORY),
        (f"ssh://git@github.com/{REPOSITORY}.git", REPOSITORY),
        ("/tmp/local/origin.git", None),
        ("https://gitlab.com/owner/repo.git", None),
    ],
)
def test_repository_url_parsing_requires_a_github_repository(url, expected):
    sys.path.insert(0, str(ROOT))
    from tools.acceptance_candidate import parse_repo_url

    assert parse_repo_url(url) == expected


def test_the_two_jobs_partition_the_same_daily_selection_without_overlap():
    _, data, _ = load_workflow()
    verify_job = data["jobs"]["verify"]
    files_job = data["jobs"]["verify-files"]
    assert "needs" not in verify_job and "needs" not in files_job, "jobs must run in parallel"

    verify_steps = steps_of(verify_job)
    files_steps = steps_of(files_job)
    verify_select = verify_steps["Select tests for this change"]
    files_select = files_steps["Select tests for this change"]
    assert "--exclude-under tests/files" in verify_select["run"]
    assert "--only-under tests/files" in files_select["run"]
    for select in (verify_select, files_select):
        assert "selected-tests.txt" in select["run"] or "selected-files.txt" in select["run"]
        assert "has_tests=true" in select["run"] and "has_tests=false" in select["run"]
        assert "未执行" in select["run"]

    verify_selected = next(
        step for name, step in verify_steps.items() if name.startswith("Test the selected")
    )
    assert "selected-tests.txt" in verify_selected["run"]
    assert "--only-under" not in verify_selected["run"]
    assert "未执行" in verify_selected["run"]

    files_selected = next(step for name, step in files_steps.items() if name.startswith("Test the selected"))
    assert "selected-files.txt" in files_selected["run"]
    assert "未执行" in files_selected["run"]


def test_postgresql_and_migration_only_run_when_there_is_a_selected_group_to_test():
    _, data, _ = load_workflow()
    verify_job = data["jobs"]["verify"]
    verify_steps = steps_of(verify_job)
    assert step_index(verify_job, "Select tests for this change") < step_index(verify_job, "Start PostgreSQL")
    assert step_index(verify_job, "Start PostgreSQL") < step_index(verify_job, "Migrate the test database")
    for name in ("Start PostgreSQL", "Migrate the test database"):
        condition = normalize(verify_steps[name]["if"])
        assert "steps.verify_candidate.outcome == 'success'" in condition
        assert "steps.select_tests.outputs.has_tests == 'true'" in condition
        assert normalize(SELECTED_IF) in condition

    files_job = data["jobs"]["verify-files"]
    files_steps = steps_of(files_job)
    assert "container" not in files_job
    assert "services" not in files_job
    assert "Start PostgreSQL" not in files_steps
    assert "Migrate the test database" not in files_steps
    assert "LORE_LIBRARY_MIGRATION_URL" not in str(files_job)
    assert "LORELIBRARY_TEST_DATABASE_URL" not in str(files_job)
