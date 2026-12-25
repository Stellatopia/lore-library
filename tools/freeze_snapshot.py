"""记录一次发布候选冻结快照，并把人读摘要从存档 JSON 再渲染出来。

    uv run python tools/freeze_snapshot.py --output-dir docs/freezes \
        [--commit HEAD] [--integration-branch feature/library-on-disk]

支持一期 `feature/library-on-disk` 和二期 `feature/knowledge-network` 两条源分支；
快照和摘要写明实际源分支及其阶段，不能把一期结果标成二期或反之。

记录一次快照只读：用 git 读提交、分支和契约文件，用 gh 读开放单和开放 PR，导出指定提交的
tests/ 到临时目录后用 pytest 收集测试数量；只在 ``--output-dir`` 写一个 JSON 和一份 Markdown
摘要，不写 GitHub，不改仓库。``--from-json`` 读取已写出的 JSON，校验格式并重新打印摘要。
退出码 0 成功，1 出错。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "lore-library-freeze-snapshot-1"
DEFAULT_INTEGRATION = "feature/library-on-disk"
SOURCE_BRANCHES = {
    "feature/library-on-disk": "一期",
    "feature/knowledge-network": "二期",
}
DEFAULT_MAIN = "main"
CONTRACTS_DIR = "specs/contracts"
COLLECTED = re.compile(r"(\d+)\s+tests?\s+collected")


class SnapshotError(Exception):
    """A refusal or failure that a person can act on."""


def _run(command, *, cwd, env=None, timeout=120, text=True):
    try:
        return subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=text,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise SnapshotError(f"找不到命令：{command[0]}") from None
    except subprocess.TimeoutExpired:
        raise SnapshotError(f"命令超过 {timeout} 秒：{' '.join(command)}") from None


def _git(root, *args, text=True, timeout=120):
    command = ["git", "-c", f"safe.directory={root.resolve()}", "-C", str(root), *args]
    result = _run(command, cwd=root, text=text, timeout=timeout)
    if result.returncode != 0:
        stderr = result.stderr if text else result.stderr.decode("utf-8", "replace")
        detail = stderr.strip() or f"退出码 {result.returncode}"
        raise SnapshotError(f"git {' '.join(args)} 失败：{detail}")
    return result.stdout


def _git_quiet(root, *args):
    command = ["git", "-c", f"safe.directory={root.resolve()}", "-C", str(root), *args]
    result = _run(command, cwd=root)
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def resolve_commit(root, ref):
    found = _git_quiet(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if not found or not re.fullmatch(r"[0-9a-f]{40,64}", found):
        raise SnapshotError(f"找不到提交：{ref}")
    return found


def resolve_branch(root, name):
    tried = [f"origin/{name}", name]
    for ref in tried:
        found = _git_quiet(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if found and re.fullmatch(r"[0-9a-f]{40,64}", found):
            return ref, found
    raise SnapshotError(f"找不到分支 {name}（试过：{'、'.join(tried)}）")


def count_commits(root, left, right):
    return int(_git(root, "rev-list", "--count", f"{left}..{right}").strip())


def contract_hashes(root, commit):
    listing = _git(root, "ls-tree", "-r", "-z", "--name-only", commit, "--", CONTRACTS_DIR)
    paths = sorted(path for path in listing.split("\0") if path)
    if not paths:
        raise SnapshotError(f"提交 {commit} 里没有契约文件（{CONTRACTS_DIR}）")
    contracts = []
    for path in paths:
        content = _git(root, "show", f"{commit}:{path}", text=False)
        contracts.append({"path": path, "sha256": hashlib.sha256(content).hexdigest()})
    return contracts


def _gh_list(root, args):
    result = _run(["gh", *args], cwd=root, timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip() or f"退出码 {result.returncode}"
        raise SnapshotError(f"gh {' '.join(args)} 失败：{detail}")
    try:
        data = json.loads(result.stdout)
    except ValueError as error:
        raise SnapshotError(f"gh {' '.join(args)} 的输出不是合法 JSON：{error}") from None
    if not isinstance(data, list):
        raise SnapshotError(f"gh {' '.join(args)} 的输出不是清单")
    return data


def _require_text(item, key, where):
    value = item.get(key)
    if not isinstance(value, str) or not value:
        raise SnapshotError(f"gh {where} 的条目缺少 {key}")
    return value


def _require_number(item, where):
    value = item.get("number")
    if not isinstance(value, int) or isinstance(value, bool):
        raise SnapshotError(f"gh {where} 的条目缺少编号")
    return value


def open_issues(root):
    raw = _gh_list(
        root,
        ["issue", "list", "--state", "open", "--limit", "1000", "--json", "number,title,url,labels"],
    )
    issues = []
    for item in raw:
        if not isinstance(item, dict):
            raise SnapshotError("gh issue list 的条目不是对象")
        labels = item.get("labels")
        if not isinstance(labels, list):
            raise SnapshotError("gh issue list 的条目缺少 labels")
        names = []
        for label in labels:
            if isinstance(label, dict) and isinstance(label.get("name"), str):
                names.append(label["name"])
            elif isinstance(label, str):
                names.append(label)
            else:
                raise SnapshotError("gh issue list 的标签格式不对")
        issues.append(
            {
                "number": _require_number(item, "issue list"),
                "title": _require_text(item, "title", "issue list"),
                "url": _require_text(item, "url", "issue list"),
                "labels": sorted(names),
            }
        )
    return sorted(issues, key=lambda issue: issue["number"])


def open_pull_requests(root):
    raw = _gh_list(
        root,
        [
            "pr",
            "list",
            "--state",
            "open",
            "--limit",
            "1000",
            "--json",
            "number,title,url,headRefName,baseRefName,author",
        ],
    )
    pulls = []
    for item in raw:
        if not isinstance(item, dict):
            raise SnapshotError("gh pr list 的条目不是对象")
        author = item.get("author")
        if isinstance(author, dict):
            login = author.get("login") or ""
        elif isinstance(author, str) or author is None:
            login = author or ""
        else:
            raise SnapshotError("gh pr list 的作者格式不对")
        if not isinstance(login, str):
            raise SnapshotError("gh pr list 的作者格式不对")
        pulls.append(
            {
                "number": _require_number(item, "pr list"),
                "title": _require_text(item, "title", "pr list"),
                "url": _require_text(item, "url", "pr list"),
                "head": _require_text(item, "headRefName", "pr list"),
                "base": _require_text(item, "baseRefName", "pr list"),
                "author": login,
            }
        )
    return sorted(pulls, key=lambda pull: pull["number"])


def test_count(root, commit):
    archive = _git(root, "archive", "--format=tar", commit, text=False, timeout=300)
    try:
        with tempfile.TemporaryDirectory(prefix="lore-freeze-") as temporary:
            base = Path(temporary)
            try:
                with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
                    tar.extractall(base, filter="data")
            except tarfile.TarError as error:
                raise SnapshotError(f"git archive {commit} 不是可读的 tar：{error}") from None
            tests = base / "tests"
            test_files = (
                sum(1 for path in tests.rglob("test_*.py") if path.is_file()) if tests.is_dir() else 0
            )
            if not tests.is_dir():
                return {
                    "count": 0,
                    "test_files": 0,
                    "method": "pytest --collect-only -q（提交里没有 tests/）",
                }
            env = {
                name: value
                for name, value in os.environ.items()
                if not name.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_", "PYTEST_"))
            }
            env.pop("PYTHONPATH", None)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            result = _run(
                [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "tests"],
                cwd=base,
                env=env,
                timeout=300,
            )
            if result.returncode not in (0, 5):
                output = (result.stdout + result.stderr)[-2000:].strip()
                raise SnapshotError(f"收集测试失败（退出码 {result.returncode}）：{output}")
            if result.returncode == 5:
                count = 0
            else:
                matches = COLLECTED.findall(result.stdout)
                if not matches:
                    raise SnapshotError("无法从 pytest 输出读出测试数量")
                count = int(matches[-1])
            return {"count": count, "test_files": test_files, "method": "pytest --collect-only -q"}
    except OSError as error:
        raise SnapshotError(f"导出提交 {commit} 收集测试失败：{error}") from None


def require_source_branch(name):
    if name not in SOURCE_BRANCHES:
        allowed = "、".join(f"{branch}（{phase}）" for branch, phase in SOURCE_BRANCHES.items())
        raise SnapshotError(f"集成分支必须是 {allowed}，实际为 {name}")
    return name


def phase_of(branch):
    return SOURCE_BRANCHES.get(branch, "未知阶段")


def record(root, commit_ref, integration_branch, main_branch):
    require_source_branch(integration_branch)
    commit = resolve_commit(root, commit_ref)
    integration_ref, integration_commit = resolve_branch(root, integration_branch)
    main_ref, main_commit = resolve_branch(root, main_branch)
    integration_ahead = count_commits(root, main_commit, integration_commit)
    main_ahead = count_commits(root, integration_commit, main_commit)
    return {
        "format": FORMAT,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "commit": commit,
        "source_phase": phase_of(integration_branch),
        "integration_branch": {
            "name": integration_branch,
            "ref": integration_ref,
            "commit": integration_commit,
        },
        "main_branch": {"name": main_branch, "ref": main_ref, "commit": main_commit},
        "commits_between": {
            "integration_ahead": integration_ahead,
            "main_ahead": main_ahead,
            "total": integration_ahead + main_ahead,
        },
        "open_issues": open_issues(root),
        "open_pull_requests": open_pull_requests(root),
        "contracts": contract_hashes(root, commit),
        "tests": test_count(root, commit),
    }


def _validate_item(index, item, fields, key):
    if not isinstance(item, dict):
        raise SnapshotError(f"快照的 {key}[{index}] 不是对象")
    for field, kind in fields.items():
        value = item.get(field)
        if not isinstance(value, kind) or isinstance(value, bool):
            raise SnapshotError(f"快照的 {key}[{index}] 的 {field} 类型不对")
        if kind is str and not value:
            raise SnapshotError(f"快照的 {key}[{index}] 缺少 {field}")


def validate_snapshot(data):
    if not isinstance(data, dict):
        raise SnapshotError("快照 JSON 不是对象")
    if data.get("format") != FORMAT:
        raise SnapshotError(f"快照格式不是 {FORMAT}：{data.get('format')!r}")
    for key in ("generated_at", "commit"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise SnapshotError(f"快照缺少字段或类型不对：{key}")
    branch_fields = {"name": str, "ref": str, "commit": str}
    for key in ("integration_branch", "main_branch"):
        branch = data.get(key)
        if not isinstance(branch, dict):
            raise SnapshotError(f"快照的 {key} 不是对象")
        for field, kind in branch_fields.items():
            if not isinstance(branch.get(field), kind) or not branch[field]:
                raise SnapshotError(f"快照的 {key}.{field} 缺失或类型不对")
    integration_name = data["integration_branch"]["name"]
    if integration_name not in SOURCE_BRANCHES:
        allowed = "、".join(SOURCE_BRANCHES)
        raise SnapshotError(f"快照的源分支必须是 {allowed}，实际为 {integration_name}")
    phase = data.get("source_phase", phase_of(integration_name))
    if phase != phase_of(integration_name):
        raise SnapshotError(f"快照的 source_phase 与源分支 {integration_name} 不符：{phase!r}")
    between = data.get("commits_between")
    if not isinstance(between, dict):
        raise SnapshotError("快照的 commits_between 不是对象")
    for field in ("integration_ahead", "main_ahead", "total"):
        value = between.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise SnapshotError(f"快照的 commits_between.{field} 不是非负整数")
    for key, fields in (
        ("open_issues", {"number": int, "title": str, "url": str, "labels": list}),
        ("open_pull_requests", {"number": int, "title": str, "url": str, "head": str, "base": str}),
        ("contracts", {"path": str, "sha256": str}),
    ):
        items = data.get(key)
        if not isinstance(items, list):
            raise SnapshotError(f"快照的 {key} 不是清单")
        for index, item in enumerate(items):
            _validate_item(index, item, fields, key)
    for index, issue in enumerate(data["open_issues"]):
        if not all(isinstance(label, str) for label in issue["labels"]):
            raise SnapshotError(f"快照的 open_issues[{index}].labels 类型不对")
    for index, pull in enumerate(data["open_pull_requests"]):
        if not isinstance(pull.get("author"), str):
            raise SnapshotError(f"快照的 open_pull_requests[{index}].author 类型不对")
    tests = data.get("tests")
    if not isinstance(tests, dict):
        raise SnapshotError("快照的 tests 不是对象")
    for field in ("count", "test_files"):
        value = tests.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise SnapshotError(f"快照的 tests.{field} 不是非负整数")
    if not isinstance(tests.get("method"), str) or not tests["method"]:
        raise SnapshotError("快照的 tests.method 缺失或类型不对")
    return data


def render_summary(snapshot):
    integration = snapshot["integration_branch"]
    main = snapshot["main_branch"]
    between = snapshot["commits_between"]
    issues = snapshot["open_issues"]
    pulls = snapshot["open_pull_requests"]
    contracts = snapshot["contracts"]
    tests = snapshot["tests"]
    phase = snapshot.get("source_phase", phase_of(integration["name"]))
    lines = [
        "# 冻结快照",
        "",
        f"- 记录时间：{snapshot['generated_at']}",
        f"- 候选提交：`{snapshot['commit']}`",
        (
            f"- 源分支（{phase}）`{integration['name']}`：`{integration['commit']}`"
            f"（引用 `{integration['ref']}`）"
        ),
        f"- main 分支 `{main['name']}`：`{main['commit']}`（引用 `{main['ref']}`）",
        (
            f"- 两者相差：集成分支领先 main {between['integration_ahead']} 个提交，"
            f"main 领先集成分支 {between['main_ahead']} 个提交，共 {between['total']} 个不同提交"
        ),
        "",
        f"## 开放单（{len(issues)}）",
        "",
    ]
    if issues:
        for issue in issues:
            labels = f"（标签：{'、'.join(issue['labels'])}）" if issue["labels"] else ""
            lines.append(f"- #{issue['number']} {issue['title']}{labels}")
    else:
        lines.append("- 无")
    lines += ["", f"## 开放 PR（{len(pulls)}）", ""]
    if pulls:
        for pull in pulls:
            lines.append(f"- #{pull['number']} {pull['head']} → {pull['base']}：{pull['title']}")
    else:
        lines.append("- 无")
    lines += ["", f"## 契约文件（{len(contracts)}）", ""]
    for contract in contracts:
        lines.append(f"- `{contract['path']}`：`{contract['sha256']}`")
    lines += [
        "",
        "## 测试",
        "",
        f"- 数量：{tests['count']} 个（测试文件 {tests['test_files']} 个，方法：{tests['method']}）",
    ]
    return "\n".join(lines) + "\n"


def write_snapshot(snapshot, output_dir):
    directory = Path(output_dir)
    if directory.exists() and (directory.is_symlink() or not directory.is_dir()):
        raise SnapshotError(f"输出目录不是普通目录：{directory}")
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SnapshotError(f"无法创建输出目录 {directory}：{error}") from None
    stem = f"{snapshot['generated_at'][:10]}-{snapshot['commit'][:8]}"
    json_path = directory / f"{stem}.json"
    summary_path = directory / f"{stem}.md"
    try:
        json_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary_path.write_text(render_summary(snapshot), encoding="utf-8")
    except OSError as error:
        raise SnapshotError(f"写快照失败：{error}") from None
    return json_path, summary_path


def read_snapshot(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise SnapshotError(f"快照 JSON 读不了：{path}（{error}）") from None
    except ValueError as error:
        raise SnapshotError(f"快照 JSON 不是合法 JSON：{path}（{error}）") from None
    return validate_snapshot(data)


def build_parser():
    parser = argparse.ArgumentParser(
        description="记录 LoreLibrary 冻结快照（只读）或从快照 JSON 重渲染摘要",
        epilog=(
            "用法：--output-dir DIR 记录新快照；--from-json FILE 读取已有快照并打印摘要。"
            "退出码：0 成功，1 出错。"
        ),
    )
    parser.add_argument("--root", default=str(ROOT), help="仓库根目录（默认本仓库）")
    parser.add_argument("--output-dir", help="把 JSON 和摘要写入这个目录")
    parser.add_argument("--from-json", dest="from_json", help="读取这个快照 JSON 并重新渲染摘要")
    parser.add_argument("--commit", default="HEAD", help="要记录的提交（默认 HEAD）")
    parser.add_argument(
        "--integration-branch",
        default=DEFAULT_INTEGRATION,
        help=(
            f"源分支名（默认 {DEFAULT_INTEGRATION}；可选 "
            + "、".join(f"{branch}（{phase}）" for branch, phase in SOURCE_BRANCHES.items())
            + "）"
        ),
    )
    parser.add_argument("--main-branch", default=DEFAULT_MAIN, help=f"main 分支名（默认 {DEFAULT_MAIN}）")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if bool(args.output_dir) == bool(args.from_json):
        parser.error("需要且只能给 --output-dir 或 --from-json 其中一个")
    try:
        if args.from_json:
            snapshot = read_snapshot(args.from_json)
            print(render_summary(snapshot), end="")
            return 0
        root = Path(args.root).resolve()
        if not root.is_dir():
            raise SnapshotError(f"仓库根目录不存在或不是目录：{root}")
        snapshot = record(root, args.commit, args.integration_branch, args.main_branch)
        json_path, summary_path = write_snapshot(snapshot, args.output_dir)
    except SnapshotError as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1
    print(render_summary(snapshot), end="")
    print(f"\n已写入 JSON：{json_path}")
    print(f"已写入摘要：{summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
