"""Run the full non-model acceptance suite locally in an isolated checkout.

Mirrors the workflow's full non-model steps: locked dependencies, Ruff static checks and
the whole ``tests/files`` suite. The database suite runs only when an explicitly named
test database is configured; without it the suite is reported as not run (exit code 3),
never as passed. All ``LORE_LIBRARY_*`` and ``LORELIBRARY_TEST_*`` variables are removed
for the non-database steps, and the database steps receive only the validated test
database settings, so no production database or model setting reaches a command.

Exit codes:
  0  every step ran and passed
  1  a step failed
  2  configuration or usage error (including an unsafe test database setting)
  3  every step that ran passed, but the database suite was not run
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EXIT_COMPLETE = 0
EXIT_FAILED = 1
EXIT_ERROR = 2
EXIT_INCOMPLETE = 3

PASS = "通过"
NOT_RUN = "没跑"
FAILED = "失败"

TEST_DATABASE_NAME = "lore_library_test"
TEST_ROLE = "lore_library_test"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
TEST_ENV_NAMES = (
    "LORELIBRARY_TEST_DATABASE_URL",
    "LORELIBRARY_TEST_ADMIN_URL",
    "LORELIBRARY_TEST_CLUSTER_ID",
)


class AcceptanceError(Exception):
    """Configuration or usage error (exit code 2)."""


@dataclass(frozen=True)
class TestDatabase:
    database_url: str
    admin_url: str
    cluster_id: str
    migration_url: str


@dataclass(frozen=True)
class Stage:
    name: str
    status: str
    detail: str


def isolated_environment() -> dict[str, str]:
    """Copy the environment without service, model and test-database settings."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("LORE_LIBRARY_") and not key.startswith("LORELIBRARY_TEST_")
    }


def _validate_test_database_url(value: str) -> None:
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("postgresql", "postgres"):
        raise AcceptanceError("LORELIBRARY_TEST_DATABASE_URL 不是 PostgreSQL URL")
    if parts.username != TEST_ROLE:
        raise AcceptanceError(f"LORELIBRARY_TEST_DATABASE_URL 必须使用 {TEST_ROLE} 登录")
    if parts.hostname not in LOOPBACK_HOSTS:
        raise AcceptanceError("LORELIBRARY_TEST_DATABASE_URL 必须连接本机回环地址")
    if parts.path.lstrip("/") != TEST_DATABASE_NAME:
        raise AcceptanceError(f"LORELIBRARY_TEST_DATABASE_URL 必须指向 {TEST_DATABASE_NAME}")
    if parts.query or parts.fragment:
        raise AcceptanceError("LORELIBRARY_TEST_DATABASE_URL 不接受额外参数")


def _parse_admin_url(value: str) -> dict[str, str]:
    try:
        tokens = shlex.split(value)
    except ValueError as error:
        raise AcceptanceError(f"LORELIBRARY_TEST_ADMIN_URL 格式不合法：{error}") from error
    params: dict[str, str] = {}
    for token in tokens:
        if "=" not in token:
            raise AcceptanceError("LORELIBRARY_TEST_ADMIN_URL 必须是 key=value 形式的 libpq 连接串")
        key, item = token.split("=", 1)
        if key in params:
            raise AcceptanceError(f"LORELIBRARY_TEST_ADMIN_URL 有重复的键：{key}")
        params[key] = item
    unexpected = sorted(set(params) - {"host", "port", "user", "dbname", "password"})
    if unexpected:
        raise AcceptanceError(f"LORELIBRARY_TEST_ADMIN_URL 含不支持的键：{', '.join(unexpected)}")
    host = params.get("host", "")
    if (
        "," in host
        or any(char.isspace() for char in host)
        or not (host.startswith("/") or host in LOOPBACK_HOSTS)
    ):
        raise AcceptanceError("LORELIBRARY_TEST_ADMIN_URL 必须连接本机 Unix socket 或本机回环地址")
    if host.startswith("/") and "password" in params:
        raise AcceptanceError("LORELIBRARY_TEST_ADMIN_URL 的 Unix socket 连接不带 password")
    if params.get("user") != "postgres":
        raise AcceptanceError("LORELIBRARY_TEST_ADMIN_URL 必须使用 postgres")
    if "dbname" in params and params["dbname"] != TEST_DATABASE_NAME:
        raise AcceptanceError(f"LORELIBRARY_TEST_ADMIN_URL 只能指向 {TEST_DATABASE_NAME}")
    if "port" in params and not re.fullmatch(r"\d+", params["port"]):
        raise AcceptanceError("LORELIBRARY_TEST_ADMIN_URL 的 port 必须是数字")
    return params


def _conninfo_value(value: str) -> str:
    if any(char.isspace() or char in "'\\" for char in value):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return value


def _migration_url(admin_params: dict[str, str]) -> str:
    values = {
        "host": admin_params["host"],
        "user": admin_params["user"],
        "dbname": TEST_DATABASE_NAME,
    }
    if "port" in admin_params:
        values["port"] = admin_params["port"]
    if "password" in admin_params:
        values["password"] = admin_params["password"]
    return " ".join(f"{key}={_conninfo_value(value)}" for key, value in values.items())


def detect_test_database(env: dict[str, str]) -> tuple[TestDatabase | None, str]:
    """Return the validated test database settings, or ``None`` with the reason."""
    database_name = env.get("LORELIBRARY_TEST_DATABASE_NAME", TEST_DATABASE_NAME)
    if database_name != TEST_DATABASE_NAME:
        raise AcceptanceError(f"LORELIBRARY_TEST_DATABASE_NAME 必须是 {TEST_DATABASE_NAME}")
    database_url = env.get("LORELIBRARY_TEST_DATABASE_URL", "")
    admin_url = env.get("LORELIBRARY_TEST_ADMIN_URL", "")
    cluster_id = env.get("LORELIBRARY_TEST_CLUSTER_ID", "")
    if database_url:
        _validate_test_database_url(database_url)
    admin_params = _parse_admin_url(admin_url) if admin_url else None
    if cluster_id and not re.fullmatch(r"\d+", cluster_id):
        raise AcceptanceError("LORELIBRARY_TEST_CLUSTER_ID 必须是数字")
    missing = [name for name in TEST_ENV_NAMES if not env.get(name)]
    if missing:
        return None, "未检测到测试数据库（缺少 " + "、".join(missing) + "）"
    assert admin_params is not None
    return (
        TestDatabase(
            database_url=database_url,
            admin_url=admin_url,
            cluster_id=cluster_id,
            migration_url=_migration_url(admin_params),
        ),
        "",
    )


def candidate_commit() -> tuple[str, bool]:
    """The candidate HEAD commit and whether the worktree has uncommitted changes."""
    head = _git("rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40,64}", head):
        raise AcceptanceError("无法确定候选提交")
    return head, bool(_git("status", "--porcelain"))


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={ROOT}", "-C", str(ROOT), *args],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AcceptanceError(f"git {' '.join(args)} 失败：{result.stderr.strip()}")
    return result.stdout.strip()


def run_command(args: list[str], *, env: dict[str, str]) -> bool:
    print(f"$ {shlex.join(args)}", flush=True)
    try:
        result = subprocess.run(args, cwd=ROOT, env=env)
    except OSError as error:
        print(f"无法执行 {args[0]}：{error}", file=sys.stderr, flush=True)
        return False
    return result.returncode == 0


def run_stages(database: TestDatabase | None, database_reason: str) -> list[Stage]:
    env = isolated_environment()
    stages: list[Stage] = []

    sync_ok = run_command(["uv", "sync", "--frozen"], env=env)
    stages.append(Stage("锁定依赖", PASS if sync_ok else FAILED, "uv sync --frozen"))
    if not sync_ok:
        skipped = "锁定依赖失败，后续步骤未跑"
        stages.extend(
            [
                Stage("静态检查", NOT_RUN, skipped),
                Stage("files 全量", NOT_RUN, skipped),
                Stage("数据库全量", NOT_RUN, skipped),
            ]
        )
        return stages

    lint_ok = run_command(["uv", "run", "ruff", "check", "."], env=env) and run_command(
        ["uv", "run", "ruff", "format", "--check", "."], env=env
    )
    stages.append(
        Stage("静态检查", PASS if lint_ok else FAILED, "uv run ruff check . ; uv run ruff format --check .")
    )

    files_ok = run_command(["uv", "run", "pytest", "-q", "tests/files"], env=env)
    stages.append(Stage("files 全量", PASS if files_ok else FAILED, "uv run pytest -q tests/files"))

    if database is None:
        stages.append(Stage("数据库全量", NOT_RUN, database_reason))
        return stages

    database_env = dict(env)
    database_env.update(
        {
            "LORELIBRARY_TEST_DATABASE_URL": database.database_url,
            "LORELIBRARY_TEST_ADMIN_URL": database.admin_url,
            "LORELIBRARY_TEST_CLUSTER_ID": database.cluster_id,
        }
    )
    migration_env = dict(database_env)
    migration_env["LORE_LIBRARY_MIGRATION_URL"] = database.migration_url
    if not run_command(["uv", "run", "python", "-m", "lore_library.migrate"], env=migration_env):
        stages.append(Stage("数据库全量", FAILED, "测试数据库迁移失败，数据库用例未跑"))
        return stages

    tests_ok = run_command(
        [
            "uv",
            "run",
            "python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(ROOT),
            "-c",
            str(ROOT / "pyproject.toml"),
            str(ROOT / "tests"),
        ],
        env=database_env,
    )
    stages.append(Stage("数据库全量", PASS if tests_ok else FAILED, "迁移后运行 tests 全量（不调模型）"))
    return stages


def summarize(head: str, dirty: bool, stages: list[Stage]) -> int:
    print()
    print("== 本地全量验收结果 ==")
    worktree = "工作区有未提交改动，结果不对应候选提交" if dirty else "工作区干净"
    print(f"候选提交: {head}（{worktree}）")
    for status in (PASS, NOT_RUN, FAILED):
        print(f"{status}:")
        items = [stage for stage in stages if stage.status == status]
        if not items:
            print("  无")
        for stage in items:
            print(f"  - {stage.name}: {stage.detail}")
    if any(stage.status == FAILED for stage in stages):
        code, note = EXIT_FAILED, "有失败，不算通过"
    elif any(stage.status == NOT_RUN for stage in stages):
        code, note = EXIT_INCOMPLETE, "有没跑的项，不算通过"
    else:
        code, note = EXIT_COMPLETE, "全部通过"
    print(f"退出码: {code}（{note}）")
    return code


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args:
        print("用法：python3 tools/local_acceptance.py（不接受参数）", file=sys.stderr)
        return EXIT_ERROR
    try:
        head, dirty = candidate_commit()
        database, database_reason = detect_test_database(dict(os.environ))
    except AcceptanceError as error:
        print(f"错误：{error}", file=sys.stderr)
        return EXIT_ERROR
    worktree = "工作区有未提交改动" if dirty else "工作区干净"
    print(f"候选提交: {head}（{worktree}）")
    stages = run_stages(database, database_reason)
    return summarize(head, dirty, stages)


if __name__ == "__main__":
    raise SystemExit(main())
