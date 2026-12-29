"""Run the full non-model acceptance suite locally in an isolated checkout.

The checkout must be the fixed designated candidate: pull request ``<PR>`` in
this repository from ``feature/library-on-disk`` (phase one) or
``feature/knowledge-network`` (phase two) into ``main``, merged at fixed
source and target SHAs in a detached worktree with no uncommitted changes. The
actual source branch comes from the PR and is reported with the candidate, so a
phase-one run can never be presented as phase two or the reverse. The candidate
is passed through ``LORELIBRARY_ACCEPTANCE_PR``,
``LORELIBRARY_ACCEPTANCE_SOURCE_SHA`` and
``LORELIBRARY_ACCEPTANCE_TARGET_SHA``; without all three, or when the merge,
branches, PR or worktree do not match, the script refuses to run any command
(exit code 2). The candidate, branches and worktree are checked again after the
suite; a change during the run is a failure (exit code 1).

Mirrors the workflow's full non-model steps: locked dependencies, Ruff static
checks and the whole ``tests/files`` suite. The database suite runs only when an
explicitly named test database is configured; without it the suite is reported
as not run (exit code 3), never as passed. Each pytest stage must produce JUnit
evidence with every required test from ``tools/test-selection.toml`` collected
and passed; a missing or skipped required test is a failure. All
``LORE_LIBRARY_*`` and ``LORELIBRARY_TEST_*`` variables are removed for the
non-database steps, and the database steps receive only the validated test
database settings, so no production database or model setting reaches a command.

Exit codes:
  0  every step ran and passed
  1  a step failed or the candidate changed during the run
  2  configuration or usage error (including an unsafe test database or a
     non-designated candidate)
  3  every step that ran passed, but the database suite was not run
"""

from __future__ import annotations

import os
import platform
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from tools.acceptance_candidate import (  # noqa: E402
    CandidateError,
    format_candidate,
    load_local_candidate,
    recheck_local_candidate,
)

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
CANDIDATE_ENV_NAMES = (
    "LORELIBRARY_ACCEPTANCE_PR",
    "LORELIBRARY_ACCEPTANCE_SOURCE_SHA",
    "LORELIBRARY_ACCEPTANCE_TARGET_SHA",
)
REQUIRED_NODE_RE = re.compile(r"tests/[A-Za-z0-9_./-]+::[A-Za-z0-9_:]+")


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


@dataclass(frozen=True)
class RequiredTests:
    files: tuple[str, ...]
    database: tuple[str, ...]


@dataclass(frozen=True)
class SuiteEvidence:
    tests: int
    passed: int
    failed: int
    skipped: int
    skipped_names: tuple[str, ...]
    missing_required: tuple[str, ...]
    skipped_required: tuple[str, ...]
    failed_required: tuple[str, ...]
    error: str = ""

    @property
    def ok(self) -> bool:
        return (
            not self.error
            and self.tests > 0
            and self.failed == 0
            and not self.missing_required
            and not self.skipped_required
            and not self.failed_required
        )

    def summary(self, required_total: int) -> str:
        parts = [f"收集 {self.tests}，通过 {self.passed}，失败 {self.failed}，跳过 {self.skipped}"]
        if self.error:
            parts.append(self.error)
        passed_required = (
            required_total
            - len(self.missing_required)
            - len(self.skipped_required)
            - len(self.failed_required)
        )
        parts.append(f"必需项通过 {max(passed_required, 0)}/{required_total}")
        if self.missing_required:
            parts.append("缺少必需项: " + ", ".join(self.missing_required))
        if self.skipped_required:
            parts.append("跳过必需项: " + ", ".join(self.skipped_required))
        if self.failed_required:
            parts.append("必需项失败: " + ", ".join(self.failed_required))
        if self.skipped_names:
            parts.append("跳过用例: " + ", ".join(self.skipped_names))
        return "；".join(parts)


def isolated_environment() -> dict[str, str]:
    """Copy the environment without service, model and test-database settings."""
    return {
        key: value
        for key, value in os.environ.items()
        if key != "PYTEST_ADDOPTS"
        and not key.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_", "LORELIBRARY_ACCEPTANCE_"))
    }


def load_required_tests(root: Path | None = None) -> RequiredTests:
    base = root or ROOT
    path = base / "tools" / "test-selection.toml"
    try:
        with path.open("rb") as handle:
            config = tomllib.load(handle)
    except OSError as error:
        raise AcceptanceError(f"必跑项对应文件读不到：{path}（{error}）") from error
    except tomllib.TOMLDecodeError as error:
        raise AcceptanceError(f"必跑项对应文件不是合法的 TOML：{path}（{error}）") from error
    acceptance = config.get("acceptance")
    if not isinstance(acceptance, dict):
        raise AcceptanceError(f"必跑项对应文件缺少 [acceptance]：{path}")
    groups: dict[str, tuple[str, ...]] = {}
    for key in ("files", "database"):
        raw = acceptance.get(key)
        if not isinstance(raw, list) or not raw:
            raise AcceptanceError(f"必跑项 [acceptance].{key} 必须是非空列表：{path}")
        nodes: list[str] = []
        for item in raw:
            if not isinstance(item, str) or not REQUIRED_NODE_RE.fullmatch(item) or ".." in Path(item).parts:
                raise AcceptanceError(f"必跑项 [acceptance].{key} 用例格式不合法：{item!r}")
            test_path = item.split("::", 1)[0]
            target = base / test_path
            if not target.is_file():
                raise AcceptanceError(f"必跑项 [acceptance].{key} 用例不存在：{item}")
            nodes.append(item)
        groups[key] = tuple(nodes)
    return RequiredTests(files=groups["files"], database=groups["database"])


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


def run_command(args: list[str], *, env: dict[str, str]) -> int:
    print(f"$ {shlex.join(args)}", flush=True)
    try:
        result = subprocess.run(args, cwd=ROOT, env=env)
    except OSError as error:
        print(f"无法执行 {args[0]}：{error}", file=sys.stderr, flush=True)
        return 127
    return result.returncode


def _version_command(args: list[str], *, env: dict[str, str]) -> str | None:
    try:
        result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True)
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def collect_versions(env: dict[str, str]) -> str:
    python_version = f"Python {platform.python_version()}"
    git_version = _version_command(["git", "--version"], env=env) or "git 未知"
    uv_version = _version_command(["uv", "--version"], env=env) or "uv 未知"
    return f"{python_version}；{git_version}；{uv_version}"


def _expected_test_identity(node: str) -> tuple[str, str]:
    path, *rest = node.split("::")
    classname = path[:-3].replace("/", ".") if path.endswith(".py") else path.replace("/", ".")
    if len(rest) == 1:
        return classname, rest[0]
    return f"{classname}.{'.'.join(rest[:-1])}", rest[-1]


def inspect_junit(path: Path, required: tuple[str, ...]) -> SuiteEvidence:
    if not path.is_file():
        return SuiteEvidence(0, 0, 0, 0, (), (), (), (), error="没有生成 JUnit 证据")
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as error:
        return SuiteEvidence(0, 0, 0, 0, (), (), (), (), error=f"JUnit 证据无法读取：{error}")
    cases = list(root.iter("testcase"))
    passed = failed = skipped = 0
    skipped_names: list[str] = []
    outcomes: dict[tuple[str, str], list[str]] = {}
    for case in cases:
        classname = case.get("classname", "")
        name = case.get("name", "")
        if case.find("failure") is not None or case.find("error") is not None:
            outcome = "failed"
            failed += 1
        elif case.find("skipped") is not None:
            outcome = "skipped"
            skipped += 1
            skipped_names.append(f"{classname}::{name}" if classname else name)
        else:
            outcome = "passed"
            passed += 1
        outcomes.setdefault((classname, name), []).append(outcome)
    missing: list[str] = []
    skipped_required: list[str] = []
    failed_required: list[str] = []
    for node in required:
        results = outcomes.get(_expected_test_identity(node), [])
        if not results:
            missing.append(node)
        elif "failed" in results:
            failed_required.append(node)
        elif "skipped" in results:
            skipped_required.append(node)
        elif "passed" not in results:
            missing.append(node)
    return SuiteEvidence(
        tests=len(cases),
        passed=passed,
        failed=failed,
        skipped=skipped,
        skipped_names=tuple(skipped_names),
        missing_required=tuple(missing),
        skipped_required=tuple(skipped_required),
        failed_required=tuple(failed_required),
    )


def run_stages(
    database: TestDatabase | None,
    database_reason: str,
    required: RequiredTests,
) -> list[Stage]:
    env = isolated_environment()
    stages: list[Stage] = []

    sync_code = run_command(["uv", "sync", "--frozen"], env=env)
    sync_detail = f"uv sync --frozen（返回码 {sync_code}）"
    stages.append(Stage("锁定依赖", PASS if sync_code == 0 else FAILED, sync_detail))
    if sync_code != 0:
        skipped = "锁定依赖失败，后续步骤未跑"
        stages.extend(
            [
                Stage("静态检查", NOT_RUN, skipped),
                Stage("files 全量", NOT_RUN, skipped),
                Stage("数据库全量", NOT_RUN, skipped),
            ]
        )
        return stages

    check_code = run_command(["uv", "run", "ruff", "check", "."], env=env)
    format_code = run_command(["uv", "run", "ruff", "format", "--check", "."], env=env)
    stages.append(
        Stage(
            "静态检查",
            PASS if check_code == 0 and format_code == 0 else FAILED,
            f"uv run ruff check .（返回码 {check_code}）；"
            f"uv run ruff format --check .（返回码 {format_code}）",
        )
    )

    with tempfile.TemporaryDirectory(prefix="lore-acceptance-evidence-") as evidence_dir:
        evidence_root = Path(evidence_dir)
        files_junit = evidence_root / "files.xml"
        files_code = run_command(
            ["uv", "run", "pytest", "-q", "tests/files", f"--junitxml={files_junit}"],
            env=env,
        )
        files_evidence = inspect_junit(files_junit, required.files)
        files_ok = files_code == 0 and files_evidence.ok
        stages.append(
            Stage(
                "files 全量",
                PASS if files_ok else FAILED,
                f"uv run pytest -q tests/files（返回码 {files_code}；"
                f"{files_evidence.summary(len(required.files))}）",
            )
        )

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
        migration_code = run_command(
            ["uv", "run", "python", "-m", "lore_library.migrate"],
            env=migration_env,
        )
        if migration_code != 0:
            stages.append(
                Stage("数据库全量", FAILED, f"测试数据库迁移失败，数据库用例未跑（返回码 {migration_code}）")
            )
            return stages

        database_junit = evidence_root / "database.xml"
        database_code = run_command(
            [
                "uv",
                "run",
                "python",
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={database_junit}",
                "--rootdir",
                str(ROOT),
                "-c",
                str(ROOT / "pyproject.toml"),
                str(ROOT / "tests"),
            ],
            env=database_env,
        )
        database_evidence = inspect_junit(database_junit, required.database)
        database_ok = database_code == 0 and database_evidence.ok
        stages.append(
            Stage(
                "数据库全量",
                PASS if database_ok else FAILED,
                f"迁移后运行 tests 全量（不调模型；返回码 {database_code}；"
                f"{database_evidence.summary(len(required.database))}）",
            )
        )
    return stages


def summarize(
    head: str,
    dirty: bool,
    stages: list[Stage],
    *,
    versions: str | None = None,
    binding: str | None = None,
) -> int:
    print()
    print("== 本地全量验收结果 ==")
    if versions:
        print(f"版本: {versions}")
    worktree = "工作区有未提交改动，结果不对应候选提交" if dirty else "工作区干净"
    print(f"候选提交: {head}（{worktree}）")
    if binding:
        print(binding)
    for status in (PASS, NOT_RUN, FAILED):
        print(f"{status}:")
        items = [stage for stage in stages if stage.status == status]
        if not items:
            print("  无")
        for stage in items:
            print(f"  - {stage.name}: {stage.detail}")
    if dirty:
        code, note = EXIT_FAILED, "工作区不干净，不算通过"
    elif any(stage.status == FAILED for stage in stages):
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
        if dirty:
            print(f"候选提交: {head}（工作区有未提交改动）")
            raise AcceptanceError("工作区有未提交改动，不是固定候选")
        database, database_reason = detect_test_database(dict(os.environ))
        required = load_required_tests()
        candidate = load_local_candidate(ROOT, dict(os.environ))
        env = isolated_environment()
        versions = collect_versions(env)
    except CandidateError as error:
        print(f"错误：{error}", file=sys.stderr)
        return EXIT_ERROR
    except AcceptanceError as error:
        print(f"错误：{error}", file=sys.stderr)
        return EXIT_ERROR
    binding = format_candidate(candidate)
    print(f"候选提交: {candidate.head_sha}（工作区干净）")
    print(binding)
    stages = run_stages(database, database_reason, required)
    try:
        recheck_local_candidate(ROOT, candidate)
        stages.append(
            Stage("候选复核", PASS, f"运行前后候选未变，工作区干净（合并提交 {candidate.head_sha}）")
        )
    except CandidateError as error:
        stages.append(Stage("候选复核", FAILED, str(error)))
    try:
        _, current_dirty = candidate_commit()
    except AcceptanceError:
        current_dirty = True
    return summarize(candidate.head_sha, current_dirty, stages, versions=versions, binding=binding)


if __name__ == "__main__":
    raise SystemExit(main())
