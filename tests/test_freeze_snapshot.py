"""The freeze snapshot tool: branch heads, open issues/PRs, contract hashes, test count and JSON reread."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/freeze_snapshot.py"
GIT = [
    "git",
    "-c",
    "user.name=Freeze Test",
    "-c",
    "user.email=freeze@example.invalid",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "init.defaultBranch=main",
]
CONTRACT_A = '{"openapi": "3.1.0", "info": {"title": "a"}}\n'
CONTRACT_B = '{"openapi": "3.1.0", "info": {"title": "b"}}\n'
ISSUES = [
    {
        "number": 12,
        "title": "更新 HTML",
        "url": "https://example.invalid/issues/12",
        "labels": [{"name": "ready"}, {"name": "bug"}],
    },
    {"number": 7, "title": "索引缺失", "url": "https://example.invalid/issues/7", "labels": []},
]
PULLS = [
    {
        "number": 20,
        "title": "较新的 PR",
        "url": "https://example.invalid/pull/20",
        "headRefName": "minion/20",
        "baseRefName": "feature/library-on-disk",
        "author": {"login": "contributor"},
    },
    {
        "number": 15,
        "title": "较旧的 PR",
        "url": "https://example.invalid/pull/15",
        "headRefName": "minion/15",
        "baseRefName": "feature/library-on-disk",
        "author": {"login": "other"},
    },
]
FAKE_GH = """#!{python}
import json
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_GH_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    print("simulated gh failure", file=sys.stderr)
    sys.exit(1)
if args[:2] == ["issue", "list"]:
    print(json.dumps({issues}, ensure_ascii=False))
elif args[:2] == ["pr", "list"]:
    print(json.dumps({pulls}, ensure_ascii=False))
else:
    print("unexpected gh command: " + " ".join(args), file=sys.stderr)
    sys.exit(1)
"""


def git(repo, *args):
    result = subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return result.stdout


def write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def setup(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    write(repo, "pyproject.toml", '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
    write(repo, "specs/contracts/a.openapi.json", CONTRACT_A)
    write(repo, "specs/contracts/files/b.openapi.json", CONTRACT_B)
    write(
        repo,
        "tests/test_sample.py",
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n",
    )
    write(repo, "notes.md", "base\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "feature/library-on-disk")
    write(
        repo,
        "tests/test_sample.py",
        "import pytest\n\n\ndef test_a():\n    assert True\n\n\n"
        '@pytest.mark.parametrize("value", [1, 2])\ndef test_b(value):\n    assert value\n\n\n'
        "def test_c():\n    assert True\n",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "feature one")
    write(repo, "specs/contracts/files/b.openapi.json", CONTRACT_B.replace('"b"', '"b2"'))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "feature two")
    feature = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "main")
    write(repo, "notes.md", "main only\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "main one")
    main = git(repo, "rev-parse", "HEAD").strip()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        FAKE_GH.format(python=sys.executable, issues=json.dumps(ISSUES), pulls=json.dumps(PULLS)),
        encoding="utf-8",
    )
    gh.chmod(0o755)
    return SimpleNamespace(
        repo=repo,
        feature=feature,
        main=main,
        base=base,
        bin_dir=bin_dir,
        log=tmp_path / "gh.log",
        out=tmp_path / "freezes",
    )


def run_script(setup, *args, env_extra=None):
    env = dict(os.environ)
    env["PATH"] = str(setup.bin_dir) + os.pathsep + env.get("PATH", "")
    env["FAKE_GH_LOG"] = str(setup.log)
    env.pop("FAKE_GH_FAIL", None)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(setup.repo), *args],
        cwd=str(setup.repo),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_snapshot_records_the_commit_and_rereads_its_json(setup):
    (setup.repo / "specs/contracts/a.openapi.json").write_text('{"dirty": true}\n', encoding="utf-8")
    write(
        setup.repo,
        "tests/test_uncommitted.py",
        "\n\n".join(f"def test_extra_{index}():\n    assert True\n" for index in range(3)),
    )
    before_status = git(setup.repo, "status", "--porcelain")
    before_head = git(setup.repo, "rev-parse", "HEAD").strip()

    result = run_script(setup, "--output-dir", str(setup.out), "--commit", setup.feature)

    assert result.returncode == 0, result.stdout + result.stderr
    files = sorted(setup.out.iterdir())
    assert len(files) == 2
    json_path = next(path for path in files if path.suffix == ".json")
    summary_path = next(path for path in files if path.suffix == ".md")
    assert json_path.stem == summary_path.stem
    assert json_path.stem.endswith(setup.feature[:8])
    snapshot = json.loads(json_path.read_text(encoding="utf-8"))
    assert snapshot["format"] == "lore-library-freeze-snapshot-1"
    assert snapshot["commit"] == setup.feature
    assert snapshot["source_phase"] == "一期"
    assert snapshot["integration_branch"] == {
        "name": "feature/library-on-disk",
        "ref": "feature/library-on-disk",
        "commit": setup.feature,
    }
    assert snapshot["main_branch"] == {"name": "main", "ref": "main", "commit": setup.main}
    assert snapshot["commits_between"] == {"integration_ahead": 2, "main_ahead": 1, "total": 3}
    assert snapshot["open_issues"] == [
        {
            "number": 7,
            "title": "索引缺失",
            "url": "https://example.invalid/issues/7",
            "labels": [],
        },
        {
            "number": 12,
            "title": "更新 HTML",
            "url": "https://example.invalid/issues/12",
            "labels": ["bug", "ready"],
        },
    ]
    assert snapshot["open_pull_requests"] == [
        {
            "number": 15,
            "title": "较旧的 PR",
            "url": "https://example.invalid/pull/15",
            "head": "minion/15",
            "base": "feature/library-on-disk",
            "author": "other",
        },
        {
            "number": 20,
            "title": "较新的 PR",
            "url": "https://example.invalid/pull/20",
            "head": "minion/20",
            "base": "feature/library-on-disk",
            "author": "contributor",
        },
    ]
    assert snapshot["contracts"] == [
        {
            "path": "specs/contracts/a.openapi.json",
            "sha256": hashlib.sha256(CONTRACT_A.encode("utf-8")).hexdigest(),
        },
        {
            "path": "specs/contracts/files/b.openapi.json",
            "sha256": hashlib.sha256(CONTRACT_B.replace('"b"', '"b2"').encode("utf-8")).hexdigest(),
        },
    ]
    assert snapshot["tests"]["count"] == 4
    assert snapshot["tests"]["test_files"] == 1
    assert snapshot["tests"]["method"] == "pytest --collect-only -q"

    summary = summary_path.read_text(encoding="utf-8")
    assert "集成分支领先 main 2 个提交" in summary
    assert "开放单（2）" in summary and "#12 更新 HTML（标签：bug、ready）" in summary
    assert "开放 PR（2）" in summary and "#20 minion/20 → feature/library-on-disk：较新的 PR" in summary
    assert "契约文件（2）" in summary
    assert snapshot["contracts"][1]["sha256"] in summary
    assert "数量：4 个" in summary
    assert "test_extra" not in summary

    reread = run_script(setup, "--from-json", str(json_path))
    assert reread.returncode == 0, reread.stderr
    assert reread.stdout == summary

    calls = [json.loads(line) for line in setup.log.read_text(encoding="utf-8").splitlines()]
    assert calls == [
        ["issue", "list", "--state", "open", "--limit", "1000", "--json", "number,title,url,labels"],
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
    ]
    assert git(setup.repo, "status", "--porcelain") == before_status
    assert git(setup.repo, "rev-parse", "HEAD").strip() == before_head


def test_snapshot_records_the_phase_two_source_branch(setup, tmp_path):
    git(setup.repo, "checkout", "-q", "-b", "feature/knowledge-network", setup.feature)
    out = tmp_path / "phase2-freezes"

    result = run_script(
        setup,
        "--output-dir",
        str(out),
        "--commit",
        setup.feature,
        "--integration-branch",
        "feature/knowledge-network",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    json_path = next(path for path in out.iterdir() if path.suffix == ".json")
    summary_path = next(path for path in out.iterdir() if path.suffix == ".md")
    snapshot = json.loads(json_path.read_text(encoding="utf-8"))
    assert snapshot["source_phase"] == "二期"
    assert snapshot["integration_branch"] == {
        "name": "feature/knowledge-network",
        "ref": "feature/knowledge-network",
        "commit": setup.feature,
    }
    summary = summary_path.read_text(encoding="utf-8")
    assert "源分支（二期）`feature/knowledge-network`" in summary
    assert "源分支（一期）" not in summary

    reread = run_script(setup, "--from-json", str(json_path))
    assert reread.returncode == 0, reread.stderr
    assert reread.stdout == summary


def test_snapshot_refuses_an_unauthorized_source_branch(setup, tmp_path):
    git(setup.repo, "checkout", "-q", "-b", "feature/not-a-release-candidate", setup.feature)

    result = run_script(
        setup,
        "--output-dir",
        str(setup.out),
        "--commit",
        setup.feature,
        "--integration-branch",
        "feature/not-a-release-candidate",
    )

    assert result.returncode == 1
    assert "集成分支必须是" in result.stderr
    assert not setup.out.exists()


def test_snapshot_refuses_a_missing_branch_and_unreadable_json(setup, tmp_path):
    missing = run_script(
        setup,
        "--output-dir",
        str(setup.out),
        "--commit",
        setup.feature,
        "--integration-branch",
        "feature/knowledge-network",
    )
    assert missing.returncode == 1
    assert "找不到分支 feature/knowledge-network" in missing.stderr
    assert not setup.out.exists()
    assert not setup.log.exists()

    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    broken = run_script(setup, "--from-json", str(bad))
    assert broken.returncode == 1
    assert "不是合法 JSON" in broken.stderr

    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"format": "other"}), encoding="utf-8")
    refused = run_script(setup, "--from-json", str(wrong))
    assert refused.returncode == 1
    assert "快照格式不是" in refused.stderr

    assert run_script(setup).returncode == 2


def test_snapshot_refuses_a_gh_failure_without_writing_output(setup):
    result = run_script(
        setup,
        "--output-dir",
        str(setup.out),
        "--commit",
        setup.feature,
        env_extra={"FAKE_GH_FAIL": "1"},
    )
    assert result.returncode == 1
    assert "gh issue list" in result.stderr and "simulated gh failure" in result.stderr
    assert not setup.out.exists()
