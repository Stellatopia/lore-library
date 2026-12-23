"""Local full acceptance entry: test database detection, status output and exit codes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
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
VALID_TEST_ENV = {
    "LORELIBRARY_TEST_DATABASE_URL": "postgresql://lore_library_test:ci@127.0.0.1:5432/lore_library_test",
    "LORELIBRARY_TEST_ADMIN_URL": "host=/var/run/postgresql user=postgres",
    "LORELIBRARY_TEST_CLUSTER_ID": "7123456789012345678",
}
FAKE_UV = """#!{python}
import json
import os
import sys

args = sys.argv[1:]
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
        log.write(json.dumps(payload) + "\\n")
if os.environ.get("FAKE_UV_FAIL") == " ".join(args):
    sys.exit(1)
sys.exit(0)
"""


def test_isolated_environment_drops_service_model_and_test_database_settings(monkeypatch):
    monkeypatch.setenv("KEEP_ME", "yes")
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", "postgresql://prod@db.example.com/lore")
    monkeypatch.setenv("LORE_LIBRARY_MIGRATION_URL", "host=/prod user=postgres")
    monkeypatch.setenv("LORE_LIBRARY_TEST_LLM_DIRECT", "1")
    for name, value in VALID_TEST_ENV.items():
        monkeypatch.setenv(name, value)

    env = isolated_environment()

    assert env["KEEP_ME"] == "yes"
    assert not [name for name in env if name.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_"))]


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


@pytest.fixture
def local_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "tools/local_acceptance.py")
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    subprocess.run([*GIT, "-C", str(repo), "init"], check=True, capture_output=True, text=True)
    subprocess.run([*GIT, "-C", str(repo), "add", "."], check=True, capture_output=True, text=True)
    subprocess.run(
        [*GIT, "-C", str(repo), "commit", "-m", "candidate"], check=True, capture_output=True, text=True
    )
    head = subprocess.run(
        [*GIT, "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(FAKE_UV.format(python=sys.executable), encoding="utf-8")
    uv.chmod(0o755)
    return SimpleNamespace(repo=repo, head=head, bin_dir=bin_dir, log=tmp_path / "uv-calls.jsonl")


def run_script(setup, env_extra=None):
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_"))
    }
    env["PATH"] = str(setup.bin_dir) + os.pathsep + env.get("PATH", "")
    env["FAKE_UV_LOG"] = str(setup.log)
    env.update(env_extra or {})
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
    passed = result.stdout.split("通过:", 1)[1].split("没跑:", 1)[0]
    not_run = result.stdout.split("没跑:", 1)[1].split("失败:", 1)[0]
    assert "锁定依赖" in passed and "静态检查" in passed and "files 全量" in passed
    assert "数据库全量" in not_run and "LORELIBRARY_TEST_DATABASE_URL" in not_run
    assert "退出码: 3" in result.stdout

    calls = calls_of(local_repo)
    args = [call["args"] for call in calls]
    assert ["sync", "--frozen"] in args
    assert ["run", "ruff", "check", "."] in args
    assert ["run", "ruff", "format", "--check", "."] in args
    assert ["run", "pytest", "-q", "tests/files"] in args
    assert not any("lore_library.migrate" in command for command in args)
    assert not any(command[:3] == ["run", "python", "-m"] for command in args)
    for call in calls:
        assert call["env"]["LORE_LIBRARY_DATABASE_URL"] is None
        assert call["env"]["LORE_LIBRARY_TEST_LLM_DIRECT"] is None
        assert call["env"]["LORELIBRARY_TEST_DATABASE_URL"] is None


def test_with_a_test_database_it_runs_migration_and_the_full_database_suite(local_repo):
    result = run_script(
        local_repo,
        {**VALID_TEST_ENV, "LORE_LIBRARY_DATABASE_URL": "postgresql://prod@db.example.com/lore"},
    )

    assert result.returncode == EXIT_COMPLETE
    passed = result.stdout.split("通过:", 1)[1].split("没跑:", 1)[0]
    assert "数据库全量" in passed
    assert "退出码: 0" in result.stdout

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

    files_tests = next(call for call in calls if call["args"] == ["run", "pytest", "-q", "tests/files"])
    assert files_tests["env"]["LORELIBRARY_TEST_DATABASE_URL"] is None


def test_a_failed_check_returns_failure_even_when_the_database_suite_did_not_run(local_repo):
    result = run_script(local_repo, {"FAKE_UV_FAIL": "run ruff check ."})

    assert result.returncode == EXIT_FAILED
    failed = result.stdout.split("失败:", 1)[1]
    assert "静态检查" in failed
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
