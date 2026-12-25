"""Bind the full non-model acceptance run to the designated integration candidate.

The designated candidate is pull request ``<PR>`` in this repository from one of
the release source branches ``feature/library-on-disk`` (phase one) or
``feature/knowledge-network`` (phase two) into ``main``. Both branch tips must
equal the fixed source and target SHAs, the candidate checkout must be the actual
merge result of source into target, and the worktree must be clean. The checks
run again after the full suite, so a branch, merge or worktree change during the
run is not a pass. The candidate keeps the actual source branch, so a phase-one
result can never be reported as phase two or the reverse.

The local entry (``tools/local_acceptance.py``) verifies a detached worktree
that was prepared with ``git merge --no-ff``. The workflow entry runs this file
as ``python tools/acceptance_candidate.py verify-ci``. For a manual dispatch the
workflow first checks out ``refs/pull/<PR>/merge``; the checked-out HEAD must
equal that merge ref and must also be the exact merge of target and source.

Exit codes for ``verify-ci``:
  0  the checked-out candidate is the specified merge of the fixed branches
  1  the candidate is wrong or changed
  2  usage error
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_BRANCHES = ("feature/library-on-disk", "feature/knowledge-network")
TARGET_BRANCH = "main"

SHA_RE = re.compile(r"[0-9a-f]{40,64}")
PR_RE = re.compile(r"[1-9][0-9]*")
ORIGIN_PATTERNS = (
    re.compile(r"https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"),
    re.compile(r"git@github\.com:(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"),
    re.compile(r"ssh://git@github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"),
)

LOCAL_PR_ENV = "LORELIBRARY_ACCEPTANCE_PR"
LOCAL_SOURCE_ENV = "LORELIBRARY_ACCEPTANCE_SOURCE_SHA"
LOCAL_TARGET_ENV = "LORELIBRARY_ACCEPTANCE_TARGET_SHA"


class CandidateError(Exception):
    """The candidate binding could not be verified."""


@dataclass(frozen=True)
class Candidate:
    repository: str
    pr: int
    source_branch: str
    source_sha: str
    target_sha: str
    head_sha: str
    tree_sha: str


def _run_git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", "-c", f"safe.directory={root}", "-C", str(root), *args],
            capture_output=True,
            text=True,
        )
    except OSError as error:
        raise CandidateError(f"无法执行 git：{error}") from error
    if check and result.returncode != 0:
        raise CandidateError(f"git {' '.join(args)} 失败：{result.stderr.strip()}")
    return result


def clean_environment() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LORE_LIBRARY_", "LORELIBRARY_TEST_", "LORELIBRARY_ACCEPTANCE_"))
    }


def parse_repo_url(url: str) -> str | None:
    for pattern in ORIGIN_PATTERNS:
        match = pattern.fullmatch(url.strip())
        if match:
            return f"{match.group('owner')}/{match.group('name')}"
    return None


def repository_from_origin(root: Path) -> str:
    result = _run_git(root, "config", "--get", "remote.origin.url", check=False)
    url = result.stdout.strip()
    if result.returncode != 0 or not url:
        raise CandidateError("找不到 origin 远程地址")
    repository = parse_repo_url(url)
    if repository is None:
        raise CandidateError(f"无法从 origin 识别本仓 GitHub 地址：{url}")
    return repository


def require_pr_number(value: str | None) -> int:
    text = (value or "").strip()
    if not PR_RE.fullmatch(text):
        raise CandidateError(f"候选 PR 号不合法：{text or '（空）'}")
    return int(text)


def require_sha(value: str | None, label: str) -> str:
    text = (value or "").strip()
    if not SHA_RE.fullmatch(text):
        raise CandidateError(f"{label} 必须是完整的 Git SHA：{text or '（空）'}")
    return text


def ls_remote(root: Path, refs: list[str]) -> dict[str, str]:
    result = _run_git(root, "ls-remote", "origin", *refs, check=False)
    if result.returncode != 0:
        raise CandidateError(f"读取 origin 引用失败：{result.stderr.strip()}")
    found: dict[str, str] = {}
    for line in result.stdout.splitlines():
        sha, separator, ref = line.partition("\t")
        if separator and ref:
            found[ref.strip()] = sha.strip()
    return found


def merge_tree(root: Path, target_sha: str, source_sha: str) -> str:
    result = _run_git(
        root,
        "merge-tree",
        "--write-tree",
        "--no-messages",
        target_sha,
        source_sha,
        check=False,
    )
    lines = result.stdout.strip().splitlines()
    tree = lines[0].strip() if lines else ""
    if result.returncode != 0 or not SHA_RE.fullmatch(tree):
        detail = result.stderr.strip() or (lines[0].strip() if lines else "")
        raise CandidateError(f"源 {source_sha} 不能干净地合并到目标 {target_sha}：{detail or '合并冲突'}")
    return tree


def verify_merge(
    root: Path,
    source_sha: str,
    target_sha: str,
    *,
    expected_head: str | None = None,
) -> tuple[str, str]:
    """Check HEAD is the actual merge of source into target in a clean worktree."""
    result = _run_git(root, "rev-parse", "HEAD")
    head = result.stdout.strip()
    if not SHA_RE.fullmatch(head):
        raise CandidateError("无法确定候选提交")
    if expected_head is not None and head != expected_head:
        raise CandidateError(f"候选提交已变化：期望 {expected_head}，实际 {head}")
    parents_result = _run_git(root, "rev-list", "--parents", "-n", "1", "HEAD")
    parents = parents_result.stdout.strip().split()
    if len(parents) != 3:
        raise CandidateError("候选提交不是两父合并提交")
    if parents[1:] != [target_sha, source_sha]:
        raise CandidateError(
            f"候选合并提交的父提交应为目标 {target_sha}、源 {source_sha}，实际为 {'、'.join(parents[1:])}"
        )
    tree = _run_git(root, "rev-parse", "HEAD^{tree}").stdout.strip()
    expected_tree = merge_tree(root, target_sha, source_sha)
    if tree != expected_tree:
        raise CandidateError(f"候选合并提交的树 {tree} 与实际临时合并结果 {expected_tree} 不一致")
    status = _run_git(root, "status", "--porcelain").stdout.strip()
    if status:
        first_lines = "；".join(status.splitlines()[:3])
        raise CandidateError(f"工作区有未提交改动，结果不对应固定候选：{first_lines}")
    return head, tree


def require_source_branch(value: str | None, label: str) -> str:
    text = (value or "").strip()
    if text not in SOURCE_BRANCHES:
        allowed = " 或 ".join(SOURCE_BRANCHES)
        raise CandidateError(f"{label} 应为 {allowed}，实际为 {text or '（空）'}")
    return text


def matching_source_branches(root: Path, source_sha: str) -> list[str]:
    refs = {branch: f"refs/heads/{branch}" for branch in SOURCE_BRANCHES}
    found = ls_remote(root, list(refs.values()))
    return [branch for branch, ref in refs.items() if found.get(ref) == source_sha]


def verify_remote_bindings(
    root: Path,
    pr: int,
    source_branch: str,
    source_sha: str,
    target_sha: str,
    *,
    require_merge_ref: bool,
) -> dict[str, str]:
    require_source_branch(source_branch, "源分支")
    source_ref = f"refs/heads/{source_branch}"
    target_ref = f"refs/heads/{TARGET_BRANCH}"
    pull_head = f"refs/pull/{pr}/head"
    pull_merge = f"refs/pull/{pr}/merge"
    refs = ls_remote(root, [source_ref, target_ref, pull_head, pull_merge])
    if refs.get(source_ref) != source_sha:
        raise CandidateError(f"{source_ref} 应为 {source_sha}，实际为 {refs.get(source_ref, '（缺失）')}")
    if refs.get(target_ref) != target_sha:
        raise CandidateError(f"{target_ref} 应为 {target_sha}，实际为 {refs.get(target_ref, '（缺失）')}")
    if refs.get(pull_head) != source_sha:
        raise CandidateError(f"{pull_head} 应为 {source_sha}，实际为 {refs.get(pull_head, '（缺失）')}")
    if require_merge_ref and not refs.get(pull_merge):
        raise CandidateError(f"PR #{pr} 没有实际合并引用 {pull_merge}")
    return refs


def validate_pr(data: object, repository: str, pr: int, source_sha: str) -> str:
    if not isinstance(data, dict):
        raise CandidateError("PR 信息不是 JSON 对象")
    if data.get("number") != pr:
        raise CandidateError(f"PR 编号不符：期望 #{pr}，实际 #{data.get('number')}")
    if data.get("state") != "open" or data.get("merged") is True:
        raise CandidateError(f"PR #{pr} 不是打开的未合并 PR（state={data.get('state')}）")
    head = data.get("head")
    base = data.get("base")
    if not isinstance(head, dict) or not isinstance(base, dict):
        raise CandidateError("PR 信息缺少 head 或 base")
    source_branch = require_source_branch(head.get("ref"), "PR 源分支")
    if base.get("ref") != TARGET_BRANCH:
        raise CandidateError(f"PR 目标分支应为 {TARGET_BRANCH}，实际为 {base.get('ref')}")
    if head.get("sha") != source_sha:
        raise CandidateError(f"PR 源分支 SHA 应为 {source_sha}，实际为 {head.get('sha')}")
    head_repo = (head.get("repo") or {}).get("full_name") if isinstance(head.get("repo"), dict) else None
    base_repo = (base.get("repo") or {}).get("full_name") if isinstance(base.get("repo"), dict) else None
    if head_repo is None or head_repo.casefold() != repository.casefold():
        raise CandidateError(f"PR 源仓库不是本仓 {repository}：{head_repo}")
    if base_repo is None or base_repo.casefold() != repository.casefold():
        raise CandidateError(f"PR 目标仓库不是本仓 {repository}：{base_repo}")
    expected_url = f"https://github.com/{repository}/pull/{pr}"
    if str(data.get("html_url", "")).casefold() != expected_url.casefold():
        raise CandidateError(f"PR 链接不属于本仓：{data.get('html_url')}")
    return source_branch


def fetch_pr_with_gh(root: Path, repository: str, pr: int) -> object:
    env = clean_environment()
    env["GH_PROMPT_DISABLED"] = "1"
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{repository}/pulls/{pr}"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
        )
    except OSError as error:
        raise CandidateError(f"无法执行 gh：{error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"退出码 {result.returncode}"
        raise CandidateError(f"读取 PR #{pr} 失败：{detail}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise CandidateError(f"gh 返回的 PR 信息不是合法 JSON：{error}") from error


def load_local_candidate(root: Path, env: dict[str, str]) -> Candidate:
    """Verify a locally prepared checkout and return its candidate binding."""
    pr = require_pr_number(env.get(LOCAL_PR_ENV))
    source_sha = require_sha(env.get(LOCAL_SOURCE_ENV), LOCAL_SOURCE_ENV)
    target_sha = require_sha(env.get(LOCAL_TARGET_ENV), LOCAL_TARGET_ENV)
    repository = repository_from_origin(root)
    head_sha, tree_sha = verify_merge(root, source_sha, target_sha)
    data = fetch_pr_with_gh(root, repository, pr)
    source_branch = validate_pr(data, repository, pr, source_sha)
    verify_remote_bindings(
        root,
        pr,
        source_branch,
        source_sha,
        target_sha,
        require_merge_ref=False,
    )
    return Candidate(
        repository=repository,
        pr=pr,
        source_branch=source_branch,
        source_sha=source_sha,
        target_sha=target_sha,
        head_sha=head_sha,
        tree_sha=tree_sha,
    )


def recheck_local_candidate(root: Path, candidate: Candidate) -> None:
    """Run after the full suite: the candidate, branches and worktree must be unchanged."""
    verify_merge(
        root,
        candidate.source_sha,
        candidate.target_sha,
        expected_head=candidate.head_sha,
    )
    data = fetch_pr_with_gh(root, candidate.repository, candidate.pr)
    source_branch = validate_pr(data, candidate.repository, candidate.pr, candidate.source_sha)
    if source_branch != candidate.source_branch:
        raise CandidateError(f"候选源分支已变化：期望 {candidate.source_branch}，实际 {source_branch}")
    verify_remote_bindings(
        root,
        candidate.pr,
        candidate.source_branch,
        candidate.source_sha,
        candidate.target_sha,
        require_merge_ref=False,
    )


def verify_ci(root: Path, env: dict[str, str]) -> Candidate:
    """Verify the checked-out ``refs/pull/<PR>/merge`` candidate inside the workflow."""
    event_name = (env.get("GITHUB_EVENT_NAME") or "").strip()
    if event_name not in {"pull_request", "workflow_dispatch"}:
        raise CandidateError(f"不支持的事件：{event_name or '（空）'}")
    repository = (env.get("GITHUB_REPOSITORY") or "").strip()
    if "/" not in repository or repository.startswith("/") or repository.endswith("/"):
        raise CandidateError(f"GITHUB_REPOSITORY 不合法：{repository or '（空）'}")
    pr = require_pr_number(env.get("CANDIDATE_PR"))
    source_sha = require_sha(env.get("CANDIDATE_SOURCE_SHA"), "CANDIDATE_SOURCE_SHA")
    target_sha = require_sha(env.get("CANDIDATE_TARGET_SHA"), "CANDIDATE_TARGET_SHA")
    origin_repository = repository_from_origin(root)
    if origin_repository.casefold() != repository.casefold():
        raise CandidateError(f"origin 仓库 {origin_repository} 与 GITHUB_REPOSITORY {repository} 不一致")
    claimed_branch = (env.get("CANDIDATE_HEAD_REF") or "").strip()
    if claimed_branch and claimed_branch not in SOURCE_BRANCHES:
        raise CandidateError(f"PR 源分支应为 {' 或 '.join(SOURCE_BRANCHES)}，实际为 {claimed_branch}")
    if event_name == "pull_request":
        if (env.get("CANDIDATE_STATE") or "").strip() != "open":
            raise CandidateError(f"PR #{pr} 不是打开状态：{env.get('CANDIDATE_STATE')}")
        source_branch = require_source_branch(claimed_branch, "PR 源分支")
        if (env.get("CANDIDATE_BASE_REF") or "").strip() != TARGET_BRANCH:
            raise CandidateError(f"PR 目标分支应为 {TARGET_BRANCH}，实际为 {env.get('CANDIDATE_BASE_REF')}")
        if (env.get("CANDIDATE_HEAD_REPO") or "").strip().casefold() != repository.casefold():
            raise CandidateError(f"PR 源仓库不是本仓 {repository}：{env.get('CANDIDATE_HEAD_REPO')}")
        if (env.get("CANDIDATE_BASE_REPO") or "").strip().casefold() != repository.casefold():
            raise CandidateError(f"PR 目标仓库不是本仓 {repository}：{env.get('CANDIDATE_BASE_REPO')}")
    else:
        matches = matching_source_branches(root, source_sha)
        if not matches:
            raise CandidateError(f"源 {source_sha} 不在允许的源分支 {' 或 '.join(SOURCE_BRANCHES)} 上")
        if len(matches) > 1:
            raise CandidateError(f"源 {source_sha} 同时匹配多个源分支 {'、'.join(matches)}，无法判定实际阶段")
        source_branch = matches[0]
        if claimed_branch and claimed_branch != source_branch:
            raise CandidateError(f"指定源分支 {claimed_branch} 与实际源分支 {source_branch} 不一致")
    head_sha, tree_sha = verify_merge(root, source_sha, target_sha)
    refs = verify_remote_bindings(
        root,
        pr,
        source_branch,
        source_sha,
        target_sha,
        require_merge_ref=True,
    )
    merge_ref = refs[f"refs/pull/{pr}/merge"]
    if head_sha != merge_ref:
        raise CandidateError(f"检出提交 {head_sha} 不是 PR #{pr} 的实际合并结果 {merge_ref}")
    return Candidate(
        repository=repository,
        pr=pr,
        source_branch=source_branch,
        source_sha=source_sha,
        target_sha=target_sha,
        head_sha=head_sha,
        tree_sha=tree_sha,
    )


def git_version() -> str:
    try:
        result = subprocess.run(["git", "--version"], capture_output=True, text=True)
    except OSError:
        return "git 未知"
    return result.stdout.strip() or "git 未知"


def uv_version() -> str:
    try:
        result = subprocess.run(["uv", "--version"], capture_output=True, text=True)
    except OSError:
        return "uv 未知"
    return result.stdout.strip() or "uv 未知"


def python_version() -> str:
    return platform.python_version()


def format_candidate(candidate: Candidate) -> str:
    return (
        f"候选绑定: PR #{candidate.pr}；源 {candidate.source_branch} {candidate.source_sha}；"
        f"目标 {TARGET_BRANCH} {candidate.target_sha}；合并提交 {candidate.head_sha}；"
        f"合并树 {candidate.tree_sha}；工作区干净"
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["verify-ci"]:
        print("用法：python3 tools/acceptance_candidate.py verify-ci", file=sys.stderr)
        return 2
    try:
        candidate = verify_ci(ROOT, dict(os.environ))
    except CandidateError as error:
        print(f"候选校验失败：{error}", file=sys.stderr)
        return 1
    print(format_candidate(candidate))
    print(f"版本: Python {python_version()}；{git_version()}；{uv_version()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
