"""Local full acceptance entry: candidate binding, test database, evidence and exit codes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.local_acceptance import (
    EXIT_COMPLETE,
    EXIT_ERROR,
    EXIT_FAILED,
    EXIT_INCOMPLETE,
    FAILED,
    NOT_RUN,
    PASS,
    AcceptanceError,
    Stage,
    detect_test_database,
    isolated_environment,
    summarize,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/local_acceptance.py"
HELPER = ROOT / "tools/acceptance_candidate.py"
SELECTION_MAP = ROOT / "tools/test-selection.toml"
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
REPOSITORY = "Stellatopia/lore-library"
GITHUB_URL = f"https://github.com/{REPOSITORY}.git"
PR_NUMBER = 7
VALID_TEST_ENV = {
    "LORELIBRARY_TEST_DATABASE_URL": "postgresql://lore_library_test:ci@127.0.0.1:5432/lore_library_test",
    "LORELIBRARY_TEST_ADMIN_URL": "host=/var/run/postgresql user=postgres",
    "LORELIBRARY_TEST_CLUSTER_ID": "7123456789012345678",
}
FAKE_UV = r"""#!{python}
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("uv 0.0.0-fake")
    sys.exit(0)
logged = os.environ.get("FAKE_UV_LOG")
if logged:
    names = (
        "LORE_LIBRARY_DATABASE_URL",
        "LORE_LIBRARY_MIGRATION_URL",
        "LORE_LIBRARY_TEST_LLM_DIRECT",
        "LORELIBRARY_TEST_DATABASE_URL",
        "LORELIBRARY_TEST_ADMIN_URL",
        "LORELIBRARY_TEST_CLUSTER_ID",
    )
    with open(logged, "a", encoding="utf-8") as log:
        payload = {{"args": args, "env": {{name: os.environ.get(name) for name in names}}}}
        log.write(json.dumps(payload) + "\n")
if os.environ.get("FAKE_UV_FAIL") == " ".join(args):
    sys.exit(1)

if "pytest" in args:
    action = os.environ.get("FAKE_UV_ACTION")
    done = os.environ.get("FAKE_UV_ACTION_DONE")
    if action and not (done and Path(done).exists()):
        if done:
            Path(done).write_text("done", encoding="utf-8")
        if action == "dirty":
            Path("dirty.txt").write_text("left behind by the suite\n", encoding="utf-8")
        elif action == "commit":
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Fake",
                    "-c",
                    "user.email=fake@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--allow-empty",
                    "-m",
                    "changed during run",
                ],
                check=True,
            )
        elif action in ("move-main", "move-feature"):
            branch = "main" if action == "move-main" else os.environ.get(
                "FAKE_UV_SOURCE_BRANCH", "feature/library-on-disk"
            )
            subprocess.run(
                [
                    "git",
                    "--git-dir",
                    os.environ["FAKE_UV_ORIGIN"],
                    "update-ref",
                    f"refs/heads/{{branch}}",
                    os.environ["FAKE_UV_NEW_SHA"],
                ],
                check=True,
            )
    junit = [arg.split("=", 1)[1] for arg in args if arg.startswith("--junitxml=")]
    if not junit:
        sys.exit(0)
    junit_path = Path(junit[0])
    files_stage = any(arg == "tests/files" or arg.endswith("/tests/files") for arg in args)
    section = "files" if files_stage else "database"
    mode = os.environ.get("FAKE_UV_FILES_MODE" if files_stage else "FAKE_UV_DATABASE_MODE", "ok")
    config = tomllib.loads(Path("tools/test-selection.toml").read_text(encoding="utf-8"))
    cases = []
    for node in config["acceptance"][section]:
        test_path, *rest = node.split("::")
        classname = test_path[:-3].replace("/", ".")
        if len(rest) == 1:
            case_class, name = classname, rest[0]
        else:
            case_class, name = f"{{classname}}.{{'.'.join(rest[:-1])}}", rest[-1]
        cases.append([case_class, name, "passed"])
    if files_stage and mode != "empty":
        cases.append(["tests.files.test_optional_qmd", "test_optional", "skipped"])
    if mode == "omit-required":
        cases = cases[1:]
    elif mode == "skip-required":
        cases[0][2] = "skipped"
    elif mode == "failed-required":
        cases[0][2] = "failed"
    elif mode == "empty":
        cases = []
    failed = sum(1 for _, _, outcome in cases if outcome == "failed")
    skipped = sum(1 for _, _, outcome in cases if outcome == "skipped")
    lines = [f'<testsuite name="fake" tests="{{len(cases)}}" failures="{{failed}}" skipped="{{skipped}}">']
    for case_class, name, outcome in cases:
        if outcome == "passed":
            lines.append(f'  <testcase classname="{{case_class}}" name="{{name}}"/>')
        elif outcome == "skipped":
            lines.append(
                f'  <testcase classname="{{case_class}}" name="{{name}}">'
                '<skipped message="optional capability"/></testcase>'
            )
        else:
            lines.append(
                f'  <testcase classname="{{case_class}}" name="{{name}}">'
                '<failure message="failed"/></testcase>'
            )
    lines.append("</testsuite>")
    junit_path.write_text("\n".join(lines), encoding="utf-8")
    if mode == "failed-required":
        sys.exit(1)
sys.exit(0)
"""

FAKE_GH = r"""#!{python}
import json
import os
import sys
import tomllib
from pathlib import Path

args = sys.argv[1:]
log = os.environ.get("FAKE_GH_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\n")
payload = os.environ.get("FAKE_GH_JSON")
second = os.environ.get("FAKE_GH_JSON_2")
counter = os.environ.get("FAKE_GH_COUNTER")
if counter:
    path = Path(counter)
    seen = int(path.read_text(encoding="utf-8")) if path.exists() else 0
    path.write_text(str(seen + 1), encoding="utf-8")
    if seen >= 1 and second:
        payload = second
if payload is None:
    print("missing fake gh payload", file=sys.stderr)
    sys.exit(1)
print(payload)
"""


def git(repo, *args, check=True):
    return subprocess.run([*GIT, "-C", str(repo), *args], check=check, capture_output=True, text=True)


def test_isolated_environment_drops_service_model_and_test_database_settings(monkeypatch):
    monkeypatch.setenv("KEEP_ME", "yes")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", "postgresql://prod@db.example.com/lore")
    monkeypatch.setenv("LORE_LIBRARY_MIGRATION_URL", "host=/prod user=postgres")
    monkeypatch.setenv("LORE_LIBRARY_TEST_LLM_DIRECT", "1")
    monkeypatch.setenv("LORELIBRARY_ACCEPTANCE_PR", "7")
    for name, value in VALID_TEST_ENV.items():
        monkeypatch.setenv(name, value)

    env = isolated_environment()

    assert env["KEEP_ME"] == "yes"
    prefixes = ("LORE_LIBRARY_", "LORELIBRARY_TEST_", "LORELIBRARY_ACCEPTANCE_")
    assert not [name for name in env if name.startswith(prefixes)]
    assert "PYTEST_ADDOPTS" not in env


def test_only_an_explicit_loopback_test_database_is_detected():
    database, reason = detect_test_database(VALID_TEST_ENV)

    assert reason == ""
    assert database is not None
    assert database.database_url == VALID_TEST_ENV["LORELIBRARY_TEST_DATABASE_URL"]
    assert database.migration_url == "host=/var/run/postgresql user=postgres dbname=lore_library_test"


def test_a_loopback_admin_authority_for_a_local_container_is_detected():
    env = {
        **VALID_TEST_ENV,
        "LORELIBRARY_TEST_ADMIN_URL": "host=127.0.0.1 port=5432 user=postgres password=local",
    }

    database, reason = detect_test_database(env)

    assert reason == ""
    assert database is not None
    assert database.migration_url == (
        "host=127.0.0.1 user=postgres dbname=lore_library_test port=5432 password=local"
    )


def test_production_database_variables_do_not_count_as_a_test_database():
    env = {
        "LORE_LIBRARY_DATABASE_URL": "postgresql://prod@db.example.com/lore",
        "LORE_LIBRARY_MIGRATION_URL": "host=/prod user=postgres",
    }

    database, reason = detect_test_database(env)

    assert database is None
    assert "缺少" in reason
    assert "LORELIBRARY_TEST_DATABASE_URL" in reason


@pytest.mark.parametrize(
    "override",
    [
        pytest.param(
            {"LORELIBRARY_TEST_DATABASE_URL": "postgresql://lore_library_test:c@127.0.0.1/lore"},
            id="wrong-test-database",
        ),
        pytest.param(
            {
                "LORELIBRARY_TEST_DATABASE_URL": "postgresql://lore_library_test:c@db.example.com/lore_library_test"
            },
            id="remote-database",
        ),
        pytest.param(
            {"LORELIBRARY_TEST_DATABASE_URL": "postgresql://prod:c@127.0.0.1/lore_library_test"},
            id="wrong-role",
        ),
        pytest.param({"LORELIBRARY_TEST_ADMIN_URL": "host=db.example.com user=postgres"}, id="remote-admin"),
        pytest.param({"LORELIBRARY_TEST_ADMIN_URL": "host=/var/run/postgresql user=root"}, id="admin-role"),
        pytest.param(
            {"LORELIBRARY_TEST_ADMIN_URL": "host=/var/run/postgresql user=postgres password=x"},
            id="admin-password",
        ),
        pytest.param({"LORELIBRARY_TEST_CLUSTER_ID": "cluster-1"}, id="non-numeric-cluster-id"),
        pytest.param({"LORELIBRARY_TEST_DATABASE_NAME": "lore_library_dev"}, id="wrong-expected-name"),
    ],
)
def test_unsafe_or_invalid_test_database_settings_are_refused(override):
    with pytest.raises(AcceptanceError):
        detect_test_database({**VALID_TEST_ENV, **override})


@pytest.mark.parametrize(
    ("stages", "code"),
    [
        ([Stage("锁定依赖", PASS, ""), Stage("数据库全量", PASS, "")], EXIT_COMPLETE),
        ([Stage("锁定依赖", PASS, ""), Stage("数据库全量", NOT_RUN, "")], EXIT_INCOMPLETE),
        ([Stage("锁定依赖", PASS, ""), Stage("数据库全量", FAILED, "")], EXIT_FAILED),
        ([Stage("锁定依赖", FAILED, ""), Stage("数据库全量", NOT_RUN, "")], EXIT_FAILED),
    ],
)
def test_summary_exit_code_distinguishes_complete_incomplete_and_failed(stages, code):
    assert summarize("a" * 40, False, stages) == code


def test_summary_lists_passed_and_not_run_separately(capsys):
    stages = [
        Stage("锁定依赖", PASS, "uv sync --frozen"),
        Stage("静态检查", PASS, "ruff"),
        Stage("files 全量", PASS, "pytest tests/files"),
        Stage("数据库全量", NOT_RUN, "未检测到测试数据库"),
    ]

    code = summarize("a" * 40, False, stages)

    assert code == EXIT_INCOMPLETE
    output = capsys.readouterr().out
    passed = output.split("通过:", 1)[1].split("没跑:", 1)[0]
    not_run = output.split("没跑:", 1)[1].split("失败:", 1)[0]
    assert "锁定依赖" in passed and "files 全量" in passed and "数据库全量" not in passed
    assert "数据库全量" in not_run and "未检测到测试数据库" in not_run
    assert "退出码: 3" in output


def test_a_dirty_worktree_in_the_summary_can_never_be_complete(capsys):
    stages = [Stage("锁定依赖", PASS, ""), Stage("files 全量", PASS, "")]

    code = summarize("a" * 40, True, stages)

    assert code == EXIT_FAILED
    output = capsys.readouterr().out
    assert "工作区有未提交改动" in output
    assert "全部通过" not in output
    assert "退出码: 1" in output


def valid_pr_payload(source, target, source_branch="feature/library-on-disk"):
    return {
        "number": PR_NUMBER,
        "state": "open",
        "merged": False,
        "head": {"ref": source_branch, "sha": source, "repo": {"full_name": REPOSITORY}},
        "base": {"ref": "main", "sha": target, "repo": {"full_name": REPOSITORY}},
        "html_url": f"https://github.com/{REPOSITORY}/pull/{PR_NUMBER}",
    }


def build_local_repo(tmp_path, source_branch):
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
    for name in ("__init__.py", "local_acceptance.py", "acceptance_candidate.py"):
        shutil.copy2(ROOT / "tools" / name, seed / "tools" / name)
    shutil.copy2(SELECTION_MAP, seed / "tools" / "test-selection.toml")
    acceptance = tomllib.loads(SELECTION_MAP.read_text(encoding="utf-8"))["acceptance"]
    for node in [*acceptance["files"], *acceptance["database"]]:
        rel, function = node.split("::", 1)
        test_file = seed / rel
        test_file.parent.mkdir(parents=True, exist_ok=True)
        existing = test_file.read_text(encoding="utf-8") if test_file.exists() else ""
        test_file.write_text(existing + f"def {function}():\n    pass\n", encoding="utf-8")
    (seed / "feature.txt").write_text("feature\n", encoding="utf-8")
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "candidate tools and feature")
    source = git(seed, "rev-parse", "HEAD").stdout.strip()
    git(seed, "push", "-q", str(origin), "main")
    git(seed, "push", "-q", str(origin), source_branch)
    git(seed, "push", "-q", str(origin), f"{source}:refs/pull/{PR_NUMBER}/head")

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
    git(repo, "fetch", "-q", "origin", f"refs/heads/{source_branch}:refs/remotes/origin/{source_branch}")
    git(repo, "checkout", "-q", "--detach", target)
    git(repo, "merge", "-q", "--no-ff", "--no-edit", source)
    head = git(repo, "rev-parse", "HEAD").stdout.strip()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, template in (("uv", FAKE_UV), ("gh", FAKE_GH)):
        path = bin_dir / name
        path.write_text(template.format(python=sys.executable), encoding="utf-8")
        path.chmod(0o755)
    return SimpleNamespace(
        tmp=tmp_path,
        repo=repo,
        origin=origin,
        source_branch=source_branch,
        head=head,
        source=source,
        target=target,
        bin_dir=bin_dir,
        log=tmp_path / "uv-calls.jsonl",
        gh_log=tmp_path / "gh-calls.jsonl",
        gh_counter=tmp_path / "gh-counter.txt",
        pr_json=valid_pr_payload(source, target, source_branch),
        pr_json_2=valid_pr_payload(source, target, source_branch),
    )


@pytest.fixture
def local_repo(tmp_path):
    return build_local_repo(tmp_path, "feature/library-on-disk")


@pytest.fixture
def local_repo_phase2(tmp_path):
    return build_local_repo(tmp_path, "feature/knowledge-network")


def run_script(setup, env_extra=None):
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_", "LORELIBRARY_ACCEPTANCE_"))
    }
    env["PATH"] = str(setup.bin_dir) + os.pathsep + env.get("PATH", "")
    env["FAKE_UV_LOG"] = str(setup.log)
    env["FAKE_GH_LOG"] = str(setup.gh_log)
    env["FAKE_GH_COUNTER"] = str(setup.gh_counter)
    env["FAKE_GH_JSON"] = json.dumps(setup.pr_json)
    env["FAKE_GH_JSON_2"] = json.dumps(setup.pr_json_2)
    env["FAKE_UV_ORIGIN"] = str(setup.origin)
    env["FAKE_UV_ACTION_DONE"] = str(setup.tmp / "uv-action-done")
    env["LORELIBRARY_ACCEPTANCE_PR"] = str(PR_NUMBER)
    env["LORELIBRARY_ACCEPTANCE_SOURCE_SHA"] = setup.source
    env["LORELIBRARY_ACCEPTANCE_TARGET_SHA"] = setup.target
    for key, value in (env_extra or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return subprocess.run(
        [sys.executable, str(setup.repo / "tools/local_acceptance.py")],
        cwd=setup.repo,
        env=env,
        capture_output=True,
        text=True,
    )


def calls_of(setup):
    if not setup.log.exists():
        return []
    return [json.loads(line) for line in setup.log.read_text(encoding="utf-8").splitlines()]


def test_without_a_test_database_it_runs_to_the_end_and_reports_not_run(local_repo):
    result = run_script(
        local_repo,
        {
            "LORE_LIBRARY_DATABASE_URL": "postgresql://prod@db.example.com/lore",
            "LORE_LIBRARY_TEST_LLM_DIRECT": "1",
        },
    )

    assert result.returncode == EXIT_INCOMPLETE
    assert f"候选提交: {local_repo.head}（工作区干净）" in result.stdout
    assert "退出码: 3" in result.stdout
    assert "全部通过" not in result.stdout
    passed = result.stdout.split("通过:", 1)[1].split("没跑:", 1)[0]
    not_run = result.stdout.split("没跑:", 1)[1].split("失败:", 1)[0]
    assert "锁定依赖" in passed and "静态检查" in passed and "files 全量" in passed
    assert "数据库全量" in not_run and "LORELIBRARY_TEST_DATABASE_URL" in not_run
    assert "必需项通过 5/5" in passed
    assert "返回码 0" in passed

    calls = calls_of(local_repo)
    args = [call["args"] for call in calls]
    assert ["sync", "--frozen"] in args
    assert ["run", "ruff", "check", "."] in args
    assert ["run", "ruff", "format", "--check", "."] in args
    assert any(
        command[:4] == ["run", "pytest", "-q", "tests/files"] and command[-1].startswith("--junitxml=")
        for command in args
    )
    assert not any("lore_library.migrate" in command for command in args)
    assert not any(command[:3] == ["run", "python", "-m"] for command in args)
    for call in calls:
        assert call["env"]["LORE_LIBRARY_DATABASE_URL"] is None
        assert call["env"]["LORE_LIBRARY_TEST_LLM_DIRECT"] is None
        assert call["env"]["LORELIBRARY_TEST_DATABASE_URL"] is None
    files_call = next(call for call in calls if call["args"][:4] == ["run", "pytest", "-q", "tests/files"])
    assert files_call["args"][-1].startswith("--junitxml=")


def test_with_a_test_database_it_runs_migration_and_the_full_database_suite(local_repo):
    result = run_script(
        local_repo,
        {**VALID_TEST_ENV, "LORE_LIBRARY_DATABASE_URL": "postgresql://prod@db.example.com/lore"},
    )

    assert result.returncode == EXIT_COMPLETE
    assert f"候选提交: {local_repo.head}（工作区干净）" in result.stdout
    assert f"候选绑定: PR #{PR_NUMBER}" in result.stdout
    assert f"源 feature/library-on-disk {local_repo.source}" in result.stdout
    assert f"目标 main {local_repo.target}" in result.stdout
    assert f"合并提交 {local_repo.head}" in result.stdout
    assert "版本: Python " in result.stdout
    assert "git version " in result.stdout and "uv 0.0.0-fake" in result.stdout
    assert "必需项通过 5/5" in result.stdout and "必需项通过 3/3" in result.stdout
    assert "返回码 0" in result.stdout
    assert "运行前后候选未变" in result.stdout
    passed = result.stdout.split("通过:", 1)[1].split("没跑:", 1)[0]
    assert "数据库全量" in passed
    assert "退出码: 0（全部通过）" in result.stdout

    calls = calls_of(local_repo)
    migration = next(
        call for call in calls if call["args"][:4] == ["run", "python", "-m", "lore_library.migrate"]
    )
    assert migration["env"]["LORE_LIBRARY_MIGRATION_URL"] == (
        "host=/var/run/postgresql user=postgres dbname=lore_library_test"
    )
    assert migration["env"]["LORE_LIBRARY_DATABASE_URL"] is None

    database_tests = next(
        call for call in calls if call["args"][:5] == ["run", "python", "-m", "pytest", "-q"]
    )
    assert database_tests["args"][-1] == str(local_repo.repo / "tests")
    assert (
        database_tests["env"]["LORELIBRARY_TEST_DATABASE_URL"]
        == VALID_TEST_ENV["LORELIBRARY_TEST_DATABASE_URL"]
    )
    assert database_tests["env"]["LORELIBRARY_TEST_ADMIN_URL"] == VALID_TEST_ENV["LORELIBRARY_TEST_ADMIN_URL"]
    assert (
        database_tests["env"]["LORELIBRARY_TEST_CLUSTER_ID"] == VALID_TEST_ENV["LORELIBRARY_TEST_CLUSTER_ID"]
    )
    assert database_tests["env"]["LORE_LIBRARY_DATABASE_URL"] is None
    assert database_tests["env"]["LORE_LIBRARY_MIGRATION_URL"] is None
    assert any(arg.startswith("--junitxml=") for arg in database_tests["args"])

    files_tests = next(call for call in calls if call["args"][:4] == ["run", "pytest", "-q", "tests/files"])
    assert files_tests["env"]["LORELIBRARY_TEST_DATABASE_URL"] is None
    assert files_tests["args"][-1].startswith("--junitxml=")


def test_the_phase_two_candidate_runs_to_complete_success(local_repo_phase2):
    result = run_script(local_repo_phase2, {**VALID_TEST_ENV})

    assert result.returncode == EXIT_COMPLETE
    assert f"候选绑定: PR #{PR_NUMBER}" in result.stdout
    assert f"源 feature/knowledge-network {local_repo_phase2.source}" in result.stdout
    assert f"目标 main {local_repo_phase2.target}" in result.stdout
    assert f"合并提交 {local_repo_phase2.head}" in result.stdout
    assert "feature/library-on-disk" not in result.stdout
    assert "退出码: 0（全部通过）" in result.stdout


def test_a_failed_check_returns_failure_even_when_the_database_suite_did_not_run(local_repo):
    result = run_script(local_repo, {"FAKE_UV_FAIL": "run ruff check ."})

    assert result.returncode == EXIT_FAILED
    failed = result.stdout.split("失败:", 1)[1]
    assert "静态检查" in failed
    assert "返回码 1" in result.stdout
    assert "退出码: 1" in result.stdout


def test_an_unsafe_test_database_is_refused_before_running_anything(local_repo):
    result = run_script(
        local_repo,
        {
            **VALID_TEST_ENV,
            "LORELIBRARY_TEST_DATABASE_URL": "postgresql://lore_library_test:c@db.example.com/lore_library_test",
        },
    )

    assert result.returncode == EXIT_ERROR
    assert "错误" in result.stderr
    assert calls_of(local_repo) == []


@pytest.mark.parametrize("change", ["tracked", "untracked"])
def test_a_dirty_checkout_is_not_a_complete_success(local_repo, change):
    if change == "tracked":
        (local_repo.repo / "pyproject.toml").write_text("[project]\nname = 'changed'\n", encoding="utf-8")
    else:
        (local_repo.repo / "untracked.txt").write_text("dirty\n", encoding="utf-8")

    result = run_script(local_repo)

    assert result.returncode != EXIT_COMPLETE
    assert result.returncode == EXIT_ERROR
    assert "工作区" in result.stderr
    assert "全部通过" not in result.stdout
    assert "退出码: 0" not in result.stdout
    assert calls_of(local_repo) == []


@pytest.mark.parametrize("missing", ["PR", "SOURCE_SHA", "TARGET_SHA"])
def test_a_missing_candidate_binding_is_refused(local_repo, missing):
    result = run_script(local_repo, {f"LORELIBRARY_ACCEPTANCE_{missing}": None})

    assert result.returncode == EXIT_ERROR
    assert "候选" in result.stderr or "SHA" in result.stderr or "PR" in result.stderr
    assert calls_of(local_repo) == []


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda p, setup: p["head"].update({"ref": "minion/not-the-candidate"}),
            id="wrong-source-ref",
        ),
        pytest.param(
            lambda p, setup: p["head"].update({"ref": "feature/not-a-release-candidate"}),
            id="unauthorized-source-branch",
        ),
        pytest.param(
            lambda p, setup: p["head"].update({"ref": "feature/knowledge-network"}),
            id="phase-two-branch-on-phase-one-candidate",
        ),
        pytest.param(
            lambda p, setup: p["base"].update({"ref": "feature/library-on-disk"}),
            id="wrong-target-ref",
        ),
        pytest.param(
            lambda p, setup: p["head"].update({"repo": {"full_name": "SomeoneElse/lore-library"}}),
            id="fork-source-repo",
        ),
        pytest.param(
            lambda p, setup: p["base"].update({"repo": {"full_name": "SomeoneElse/lore-library"}}),
            id="wrong-target-repo",
        ),
        pytest.param(lambda p, setup: p.update({"state": "closed"}), id="closed-pr"),
        pytest.param(lambda p, setup: p.update({"merged": True}), id="merged-pr"),
        pytest.param(lambda p, setup: p.update({"number": PR_NUMBER + 1}), id="wrong-pr-number"),
        pytest.param(
            lambda p, setup: p.update({"html_url": "https://github.com/Other/repo/pull/7"}),
            id="wrong-pr-url",
        ),
        pytest.param(lambda p, setup: p["head"].update({"sha": "0" * 40}), id="wrong-pr-head-sha"),
        pytest.param(lambda p, setup: p["head"].update({"repo": None}), id="missing-head-repo"),
    ],
)
def test_a_pr_that_is_not_the_designated_candidate_is_refused(local_repo, mutate):
    payload = json.loads(json.dumps(local_repo.pr_json))
    mutate(payload, local_repo)
    local_repo.pr_json = payload

    result = run_script(local_repo)

    assert result.returncode == EXIT_ERROR
    assert "错误" in result.stderr
    assert "全部通过" not in result.stdout
    assert calls_of(local_repo) == []


@pytest.mark.parametrize("branch", ["main", "feature/library-on-disk"])
def test_a_wrong_source_or_target_branch_tip_is_refused(local_repo, branch):
    other = local_repo.source if branch == "main" else local_repo.target
    git(local_repo.origin, "update-ref", f"refs/heads/{branch}", other)

    result = run_script(local_repo)

    assert result.returncode == EXIT_ERROR
    assert "错误" in result.stderr
    assert calls_of(local_repo) == []


def test_a_wrong_phase_two_source_branch_tip_is_refused(local_repo_phase2):
    git(
        local_repo_phase2.origin,
        "update-ref",
        "refs/heads/feature/knowledge-network",
        local_repo_phase2.target,
    )

    result = run_script(local_repo_phase2)

    assert result.returncode == EXIT_ERROR
    assert (
        "错误：refs/heads/feature/knowledge-network 应为 "
        f"{local_repo_phase2.source}，实际为 {local_repo_phase2.target}"
    ) in result.stderr
    assert calls_of(local_repo_phase2) == []


@pytest.mark.parametrize(
    ("env_key", "value"),
    [
        ("LORELIBRARY_ACCEPTANCE_SOURCE_SHA", "0" * 40),
        ("LORELIBRARY_ACCEPTANCE_TARGET_SHA", "0" * 40),
    ],
)
def test_a_candidate_env_sha_that_does_not_match_the_merge_is_refused(local_repo, env_key, value):
    result = run_script(local_repo, {env_key: value})

    assert result.returncode == EXIT_ERROR
    assert calls_of(local_repo) == []


def test_a_non_merge_checkout_is_refused(local_repo):
    git(local_repo.repo, "checkout", "-q", "--detach", local_repo.source)

    result = run_script(local_repo)

    assert result.returncode == EXIT_ERROR
    assert "合并" in result.stderr
    assert calls_of(local_repo) == []


def test_a_merge_commit_with_reversed_parents_is_refused(local_repo):
    tree = git(local_repo.repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    reversed_merge = subprocess.run(
        [
            *GIT,
            "-C",
            str(local_repo.repo),
            "commit-tree",
            tree,
            "-p",
            local_repo.source,
            "-p",
            local_repo.target,
            "-m",
            "reversed parents",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    git(local_repo.repo, "checkout", "-q", "--detach", reversed_merge)

    result = run_script(local_repo)

    assert result.returncode == EXIT_ERROR
    assert "父提交" in result.stderr
    assert calls_of(local_repo) == []


def test_a_merge_commit_with_a_modified_tree_is_refused(local_repo):
    (local_repo.repo / "extra.txt").write_text("not in the actual merge\n", encoding="utf-8")
    git(local_repo.repo, "add", "extra.txt")
    git(local_repo.repo, "commit", "-q", "--amend", "--no-edit")
    modified = git(local_repo.repo, "rev-parse", "HEAD").stdout.strip()
    assert modified != local_repo.head

    result = run_script(local_repo)

    assert result.returncode == EXIT_ERROR
    assert "合并" in result.stderr
    assert calls_of(local_repo) == []


@pytest.mark.parametrize("action", ["dirty", "commit", "move-main", "move-feature"])
def test_a_change_during_the_run_cannot_be_a_complete_success(local_repo, action):
    env = {"FAKE_UV_ACTION": action}
    if action == "move-main":
        env["FAKE_UV_NEW_SHA"] = local_repo.source
    if action == "move-feature":
        env["FAKE_UV_NEW_SHA"] = local_repo.target

    result = run_script(local_repo, env)

    assert result.returncode == EXIT_FAILED
    failed = result.stdout.split("失败:", 1)[1]
    assert "候选复核" in failed
    assert "全部通过" not in result.stdout
    assert "退出码: 1" in result.stdout


def test_a_pr_change_during_the_run_cannot_be_a_complete_success(local_repo):
    changed = json.loads(json.dumps(local_repo.pr_json))
    changed["head"]["sha"] = "0" * 40
    local_repo.pr_json_2 = changed

    result = run_script(local_repo)

    assert result.returncode == EXIT_FAILED
    failed = result.stdout.split("失败:", 1)[1]
    assert "候选复核" in failed
    assert "全部通过" not in result.stdout
    assert "退出码: 1" in result.stdout


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("omit-required", "缺少必需项"),
        ("skip-required", "跳过必需项"),
        ("failed-required", "必需项失败"),
        ("empty", "缺少必需项"),
    ],
)
def test_a_missing_or_skipped_required_files_test_is_not_a_complete_success(local_repo, mode, expected):
    result = run_script(local_repo, {"FAKE_UV_FILES_MODE": mode})

    assert result.returncode == EXIT_FAILED
    failed = result.stdout.split("失败:", 1)[1]
    assert "files 全量" in failed
    assert expected in failed
    assert "全部通过" not in result.stdout
    assert "退出码: 1" in result.stdout


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("omit-required", "缺少必需项"),
        ("skip-required", "跳过必需项"),
        ("empty", "缺少必需项"),
    ],
)
def test_a_missing_or_skipped_required_database_test_is_not_a_complete_success(local_repo, mode, expected):
    result = run_script(local_repo, {**VALID_TEST_ENV, "FAKE_UV_DATABASE_MODE": mode})

    assert result.returncode == EXIT_FAILED
    failed = result.stdout.split("失败:", 1)[1]
    assert "数据库全量" in failed
    assert expected in failed
    assert "全部通过" not in result.stdout
    assert "退出码: 1" in result.stdout
