"""Operator scripts for the local files service: start, config check, backup and restore.

All directories are temporary and the data is synthetic. No database and no real model is used.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from lore_library import library_disk
from lore_library.app import create_app
from lore_library.files_api import lock_path
from lore_library.library_hub import LibraryHub
from tools.check_config import parse_proc_environ, parse_ps_environ

ROOT = Path(__file__).resolve().parents[1]
START = ROOT / "tools/start_local.py"
CHECK = ROOT / "tools/check_config.py"
BACKUP = ROOT / "tools/backup_library.py"
MODEL_ENV = {
    "LORE_LIBRARY_MODEL": "zhipuai-coding-plan/synthetic-model",
    "LORE_LIBRARY_LLM_BASE_URL": "http://127.0.0.1:9/v1",
    "LORE_LIBRARY_TOKEN_COMMAND": "/bin/echo synthetic-key",
}
SOURCE = b"zheron252q stock is 37 cans\nsecond line\n"
SOURCE_NAME = "zheron252q-stock.md"


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def base_env(home, **extra):
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("LORE_LIBRARY_", "LORELIBRARY_"))
    }
    env["HOME"] = str(home)
    env.update(extra)
    return env


def run_tool(script, args, env=None, timeout=120):
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def git(cwd, *args):
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    result = subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=Synthetic Test",
            "-c",
            "user.email=synthetic@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def make_library(root, name="synthetic-library", data=SOURCE):
    """A real library with one raw source below ``root``; return its id and directory."""
    root.mkdir(parents=True, exist_ok=True)
    hub = LibraryHub.open(root)
    try:
        library = hub.create(name=name, title="合成资料库", description="合成数据")
        try:
            path, content = library_disk.raw_file(
                SOURCE_NAME, data, ingested=date(2026, 12, 24), kind="articles", taken=[]
            )
            library.apply({path: content}, "ingest", "合成来源")
            return library.config()["wiki_id"], library.path
        finally:
            library.close()
    finally:
        hub.close()


def worktree_files(directory):
    """Every file below ``directory`` except ``.git``, by relative path and bytes."""
    held = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if relative.parts[0] == ".git":
            continue
        if path.is_file():
            held[relative.as_posix()] = path.read_bytes()
    return held


def write_run(runtime_dir, library_id, kind="compile"):
    directory = runtime_dir / "runs"
    directory.mkdir(parents=True, exist_ok=True)
    run_id = str(uuid.uuid4())
    record = {
        "kind": kind,
        "run_id": run_id,
        "library_id": library_id,
        "started_at": "2026-12-24T00:00:00Z",
        "ended_at": "2026-12-24T00:00:01Z",
        "calls": [],
    }
    path = directory / f"{kind}-{run_id}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


@contextmanager
def lock_held(runtime_dir, root):
    path = lock_path(Path(runtime_dir).resolve(), Path(root).absolute())
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextmanager
def service_process(env):
    """The service started by ``start_local.py``, waited until ``/openapi.json`` answers."""
    port = int(env["LORE_LIBRARY_PORT"])
    process = subprocess.Popen(
        [sys.executable, str(START)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 30
    try:
        while True:
            if process.poll() is not None:
                _, error = process.communicate()
                raise AssertionError(f"the service ended before answering:\n{error}")
            try:
                client = httpx.Client(trust_env=False, timeout=1)
                try:
                    if client.get(f"http://127.0.0.1:{port}/openapi.json").status_code == 200:
                        break
                finally:
                    client.close()
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                process.kill()
                process.communicate()
                raise AssertionError("the service did not answer within 30 seconds")
            time.sleep(0.1)
        yield process, port
    finally:
        process.terminate()
        try:
            process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()


# -- start_local.py ----------------------------------------------------------------------------


def test_start_check_uses_default_paths_under_home(tmp_path):
    port = free_port()
    env = base_env(tmp_path, LORE_LIBRARY_PORT=str(port))
    result = run_tool(START, ["--check"], env=env)
    assert result.returncode == 0, result.stderr
    root = tmp_path / ".local/share/stellatopia/libraries"
    runtime = tmp_path / ".local/share/stellatopia/runtime"
    assert root.is_dir() and runtime.is_dir()
    assert str(root) in result.stdout and str(runtime) in result.stdout
    assert f"http://127.0.0.1:{port}" in result.stdout


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"LORE_LIBRARY_HOST": "0.0.0.0"}, "127.0.0.1 或 ::1"),
        ({"LORE_LIBRARY_PORT": "abc"}, "LORE_LIBRARY_PORT"),
        ({"LORE_LIBRARY_PORT": "70000"}, "LORE_LIBRARY_PORT"),
        ({"LORE_LIBRARY_STORAGE": "postgres"}, "files 模式"),
        ({"LORE_LIBRARY_ROOT": "relative/libraries"}, "绝对路径"),
        ({"LORE_LIBRARY_ROOT": ""}, "不能是空值"),
    ],
)
def test_start_refuses_bad_settings(tmp_path, changes, expected):
    env = base_env(tmp_path, LORE_LIBRARY_PORT=str(free_port()))
    env.update(changes)
    result = run_tool(START, ["--check"], env=env)
    assert result.returncode != 0
    assert expected in result.stderr


def test_start_refuses_a_root_inside_a_repository(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git(checkout, "init", "--quiet", "--initial-branch=main")
    root = checkout / "libraries"
    env = base_env(tmp_path, LORE_LIBRARY_ROOT=str(root), LORE_LIBRARY_PORT=str(free_port()))
    result = run_tool(START, ["--check"], env=env)
    assert result.returncode != 0
    assert "Git 仓库" in result.stderr
    assert not root.exists()


def test_start_refuses_a_root_through_a_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    env = base_env(tmp_path, LORE_LIBRARY_ROOT=str(link / "libraries"), LORE_LIBRARY_PORT=str(free_port()))
    result = run_tool(START, ["--check"], env=env)
    assert result.returncode != 0
    assert "符号链接" in result.stderr


def test_start_refuses_a_directory_that_is_not_a_hub(tmp_path):
    root = tmp_path / "libraries"
    root.mkdir()
    (root / "notes.txt").write_text("synthetic\n", encoding="utf-8")
    env = base_env(tmp_path, LORE_LIBRARY_ROOT=str(root), LORE_LIBRARY_PORT=str(free_port()))
    result = run_tool(START, ["--check"], env=env)
    assert result.returncode != 0
    assert "不是库根目录" in result.stderr and "wikis.json" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
@pytest.mark.parametrize(
    ("variable", "label"),
    [
        ("LORE_LIBRARY_ROOT", "库根目录 不可写"),
        ("LORE_LIBRARY_RUNTIME_DIR", "运行目录 不可写"),
    ],
)
def test_start_refuses_an_unwritable_directory(tmp_path, variable, label):
    target = tmp_path / "locked"
    target.mkdir()
    target.chmod(0o500)
    try:
        env = base_env(tmp_path, LORE_LIBRARY_PORT=str(free_port()), **{variable: str(target)})
        result = run_tool(START, ["--check"], env=env)
        assert result.returncode != 0
        assert label in result.stderr and str(target) in result.stderr
    finally:
        target.chmod(0o700)


def test_start_refuses_a_port_in_use(tmp_path):
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        port = held.getsockname()[1]
        env = base_env(tmp_path, LORE_LIBRARY_PORT=str(port))
        result = run_tool(START, ["--check"], env=env)
    assert result.returncode != 0
    assert "端口" in result.stderr and "占用" in result.stderr


def test_start_serves_the_files_storage_and_stops(tmp_path):
    port = free_port()
    env = base_env(tmp_path, LORE_LIBRARY_PORT=str(port), **MODEL_ENV)
    with service_process(env) as (_process, served_port):
        assert served_port == port
        client = httpx.Client(trust_env=False, timeout=5)
        try:
            document = client.get(f"http://127.0.0.1:{port}/openapi.json").json()
            assert document["info"]["title"] == "LoreLibrary on-disk library API"
            assert client.get(f"http://127.0.0.1:{port}/page/libraries").status_code == 200
        finally:
            client.close()
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0


# -- check_config.py ---------------------------------------------------------------------------


def test_environment_parsers_keep_values_with_spaces():
    proc = parse_proc_environ(b"LORE_LIBRARY_MODEL=a/b\0OTHER=1\0LORE_LIBRARY_MODEL_OUTPUT_LIMIT=16384\0")
    assert proc == {
        "LORE_LIBRARY_MODEL": "a/b",
        "OTHER": "1",
        "LORE_LIBRARY_MODEL_OUTPUT_LIMIT": "16384",
    }
    text = (
        "  PID TT STAT TIME COMMAND\n"
        "  123 ?? S 0:01 python -m lore_library "
        "LORE_LIBRARY_MODEL=a/b LORE_LIBRARY_TOKEN_COMMAND=/bin/echo my key "
        "LORE_LIBRARY_MODEL_OUTPUT_LIMIT=16384 OTHER=1\n"
    )
    ps = parse_ps_environ(text)
    assert ps["LORE_LIBRARY_MODEL"] == "a/b"
    assert ps["LORE_LIBRARY_TOKEN_COMMAND"] == "/bin/echo my key"
    assert ps["LORE_LIBRARY_MODEL_OUTPUT_LIMIT"] == "16384"


def test_check_config_reports_model_and_output_limit_while_running(tmp_path):
    port = free_port()
    env = base_env(tmp_path, LORE_LIBRARY_PORT=str(port), **MODEL_ENV)
    with service_process(env) as (process, _port):
        result = run_tool(CHECK, ["--pid", str(process.pid), "--port", str(port)], env=base_env(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "zhipuai-coding-plan/synthetic-model" in result.stdout
    assert "low" in result.stdout
    assert "16384" in result.stdout
    assert "检查通过" in result.stdout


@pytest.mark.skipif(shutil.which("lsof") is None, reason="lsof is needed to find the process by port")
def test_check_config_finds_the_process_by_port(tmp_path):
    port = free_port()
    env = base_env(tmp_path, LORE_LIBRARY_PORT=str(port), **MODEL_ENV)
    with service_process(env):
        result = run_tool(CHECK, ["--port", str(port)], env=base_env(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "16384" in result.stdout


def test_check_config_reports_a_different_output_limit_and_checks_it(tmp_path):
    port = free_port()
    env = base_env(
        tmp_path,
        LORE_LIBRARY_PORT=str(port),
        LORE_LIBRARY_MODEL_OUTPUT_LIMIT="32768",
        **MODEL_ENV,
    )
    with service_process(env) as (process, _port):
        failed = run_tool(CHECK, ["--pid", str(process.pid), "--port", str(port)], env=base_env(tmp_path))
        passed = run_tool(
            CHECK,
            ["--pid", str(process.pid), "--port", str(port), "--expect-output-limit", "32768"],
            env=base_env(tmp_path),
        )
    assert failed.returncode != 0
    assert "32768" in failed.stdout and "16384" in failed.stderr
    assert passed.returncode == 0, passed.stderr
    assert "输出上限：32768" in passed.stdout


def test_check_config_reports_missing_model_and_missing_process(tmp_path):
    port = free_port()
    env = base_env(tmp_path, LORE_LIBRARY_PORT=str(port))
    with service_process(env) as (process, _port):
        missing = run_tool(CHECK, ["--pid", str(process.pid), "--port", str(port)], env=base_env(tmp_path))
    assert missing.returncode != 0
    assert "模型：未配置" in missing.stdout
    assert "LORE_LIBRARY_MODEL" in missing.stderr
    gone = run_tool(CHECK, ["--pid", "999999", "--port", str(port)], env=base_env(tmp_path))
    assert gone.returncode != 0 and "不在运行" in gone.stderr


# -- backup_library.py -------------------------------------------------------------------------


def test_backup_and_restore_into_the_same_root(tmp_path):
    root = tmp_path / "libraries"
    runtime = tmp_path / "runtime"
    identity, library_dir = make_library(root)
    article = library_dir / "wiki/references/stock.md"
    article.write_text('---\ntitle: "Stock"\n---\n\n37 cans\n', encoding="utf-8")
    git(library_dir, "add", "wiki/references/stock.md")
    git(library_dir, "commit", "-q", "-m", "synthetic article")
    own_run = write_run(runtime, identity)
    other_run = write_run(runtime, str(uuid.uuid4()))
    before_files = worktree_files(library_dir)
    before_commits = git(library_dir, "rev-list", "--count", "HEAD").strip()

    archive = tmp_path / "backup.tar.gz"
    env = base_env(tmp_path)
    saved = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root),
            "--runtime-dir",
            str(runtime),
            "--library",
            "synthetic-library",
            "--to",
            str(archive),
        ],
        env=env,
    )
    assert saved.returncode == 0, saved.stderr
    assert "已备份库 synthetic-library" in saved.stdout
    with tarfile.open(archive, "r:gz") as tar:
        names = set(tar.getnames())
        manifest = json.load(tar.extractfile("manifest.json"))
    assert manifest["format"] == "lore-library-backup-1"
    assert manifest["library"] == {
        "name": "synthetic-library",
        "id": identity,
        "description": "合成数据",
    }
    assert "library/config.md" in names
    assert "library/.git/HEAD" in names
    assert f"runs/{own_run.name}" in names
    assert f"runs/{other_run.name}" not in names

    shutil.rmtree(library_dir)
    restored = run_tool(
        BACKUP,
        ["restore", "--root", str(root), "--runtime-dir", str(runtime), "--from", str(archive)],
        env=env,
    )
    assert restored.returncode == 0, restored.stderr
    assert "已恢复库 synthetic-library" in restored.stdout
    assert worktree_files(library_dir) == before_files
    assert git(library_dir, "rev-list", "--count", "HEAD").strip() == before_commits
    assert own_run.is_file() and other_run.is_file()
    with TestClient(create_app(storage="files", library_root=root, runtime_dir=runtime)) as client:
        record = client.get(f"/v1/libraries/{identity}")
        assert record.status_code == 200, record.text
        sources = client.get(f"/v1/libraries/{identity}/sources").json()["items"]
        assert len(sources) == 1
        content = client.get(f"/v1/libraries/{identity}/sources/{sources[0]['id']}/content")
        assert content.content == SOURCE
        assert hashlib.sha256(SOURCE).hexdigest() == sources[0]["id"]


def test_restore_into_a_fresh_root_registers_the_library(tmp_path):
    root = tmp_path / "source"
    runtime = tmp_path / "source-runtime"
    identity, library_dir = make_library(root)
    run = write_run(runtime, identity)
    archive = tmp_path / "backup.tar.gz"
    env = base_env(tmp_path)
    saved = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root),
            "--runtime-dir",
            str(runtime),
            "--library",
            "synthetic-library",
            "--to",
            str(archive),
        ],
        env=env,
    )
    assert saved.returncode == 0, saved.stderr
    target_root = tmp_path / "restored"
    target_runtime = tmp_path / "restored-runtime"
    restored = run_tool(
        BACKUP,
        [
            "restore",
            "--root",
            str(target_root),
            "--runtime-dir",
            str(target_runtime),
            "--from",
            str(archive),
        ],
        env=env,
    )
    assert restored.returncode == 0, restored.stderr
    assert (target_root / "topics/synthetic-library").is_dir()
    wikis = json.loads((target_root / "wikis.json").read_text(encoding="utf-8"))["wikis"]
    assert wikis["synthetic-library"]["id"] == identity
    assert worktree_files(target_root / "topics/synthetic-library") == worktree_files(library_dir)
    assert (target_runtime / "runs" / run.name).is_file()
    with TestClient(
        create_app(storage="files", library_root=target_root, runtime_dir=target_runtime)
    ) as client:
        listed = client.get("/v1/libraries").json()["items"]
        assert [item["id"] for item in listed] == [identity]
        assert client.get(f"/v1/libraries/{identity}/sources").status_code == 200


def test_backup_and_restore_refuse_conflicts_and_missing_pieces(tmp_path):
    root = tmp_path / "libraries"
    runtime = tmp_path / "runtime"
    identity, library_dir = make_library(root)
    env = base_env(tmp_path)
    missing = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root),
            "--runtime-dir",
            str(runtime),
            "--library",
            "no-such-library",
            "--to",
            str(tmp_path / "none.tar.gz"),
        ],
        env=env,
    )
    assert missing.returncode != 0
    assert "没有名为" in missing.stderr and "synthetic-library" in missing.stderr
    absent_root = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(tmp_path / "absent"),
            "--runtime-dir",
            str(runtime),
            "--library",
            "synthetic-library",
            "--to",
            str(tmp_path / "none.tar.gz"),
        ],
        env=env,
    )
    assert absent_root.returncode != 0 and "库根目录不存在" in absent_root.stderr
    archive = tmp_path / "backup.tar.gz"
    saved = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root),
            "--runtime-dir",
            str(runtime),
            "--library",
            "synthetic-library",
            "--to",
            str(archive),
        ],
        env=env,
    )
    assert saved.returncode == 0, saved.stderr
    duplicate = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root),
            "--runtime-dir",
            str(runtime),
            "--library",
            "synthetic-library",
            "--to",
            str(archive),
        ],
        env=env,
    )
    assert duplicate.returncode != 0 and "已存在" in duplicate.stderr
    not_archive = tmp_path / "not-a-backup.tar.gz"
    not_archive.write_text("synthetic, not a tar\n", encoding="utf-8")
    broken = run_tool(
        BACKUP, ["restore", "--from", str(not_archive), "--root", str(tmp_path / "out")], env=env
    )
    assert broken.returncode != 0 and "读备份失败" in broken.stderr
    no_archive = run_tool(BACKUP, ["restore", "--from", str(tmp_path / "absent.tar.gz")], env=env)
    assert no_archive.returncode != 0 and "备份文件不存在" in no_archive.stderr
    with lock_held(runtime, root):
        running = run_tool(
            BACKUP,
            [
                "backup",
                "--root",
                str(root),
                "--runtime-dir",
                str(runtime),
                "--library",
                "synthetic-library",
                "--to",
                str(tmp_path / "running.tar.gz"),
            ],
            env=env,
        )
        restoring = run_tool(
            BACKUP,
            ["restore", "--root", str(root), "--runtime-dir", str(runtime), "--from", str(archive)],
            env=env,
        )
    assert running.returncode != 0 and "服务正在" in running.stderr
    assert restoring.returncode != 0 and "服务正在" in restoring.stderr


def test_restore_refuses_a_same_name_library_with_another_identity(tmp_path):
    root_a = tmp_path / "a"
    runtime_a = tmp_path / "ra"
    identity_a, _ = make_library(root_a)
    archive = tmp_path / "backup.tar.gz"
    env = base_env(tmp_path)
    saved = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root_a),
            "--runtime-dir",
            str(runtime_a),
            "--library",
            "synthetic-library",
            "--to",
            str(archive),
        ],
        env=env,
    )
    assert saved.returncode == 0, saved.stderr
    root_b = tmp_path / "b"
    runtime_b = tmp_path / "rb"
    identity_b, library_b = make_library(root_b)
    assert identity_b != identity_a
    before = worktree_files(library_b)
    refused = run_tool(
        BACKUP,
        ["restore", "--root", str(root_b), "--runtime-dir", str(runtime_b), "--from", str(archive)],
        env=env,
    )
    assert refused.returncode != 0
    assert "同名的库" in refused.stderr and "拒绝覆盖" in refused.stderr
    assert worktree_files(library_b) == before

    root_c = tmp_path / "c"
    runtime_c = tmp_path / "rc"
    make_library(root_c, name="another-library")
    occupied = root_c / "topics/synthetic-library"
    occupied.mkdir(parents=True)
    existing_dir = run_tool(
        BACKUP,
        ["restore", "--root", str(root_c), "--runtime-dir", str(runtime_c), "--from", str(archive)],
        env=env,
    )
    assert existing_dir.returncode != 0
    assert "目标库目录已存在" in existing_dir.stderr
    assert list(occupied.iterdir()) == []


def test_optional_separate_source_root_round_trip(tmp_path):
    root = tmp_path / "libraries"
    runtime = tmp_path / "runtime"
    identity, _ = make_library(root)
    source_root = tmp_path / "source-root"
    original = source_root / identity / "0123456789abcdef.pdf"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"%PDF-1.4 synthetic bytes\n")
    archive = tmp_path / "backup.tar.gz"
    env = base_env(tmp_path)
    saved = run_tool(
        BACKUP,
        [
            "backup",
            "--root",
            str(root),
            "--runtime-dir",
            str(runtime),
            "--library",
            "synthetic-library",
            "--source-root",
            str(source_root),
            "--to",
            str(archive),
        ],
        env=env,
    )
    assert saved.returncode == 0, saved.stderr
    with tarfile.open(archive, "r:gz") as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
        names = set(tar.getnames())
    assert manifest["originals"] is True
    assert f"originals/{identity}/0123456789abcdef.pdf" in names
    restored_root = tmp_path / "restored"
    missing_root = run_tool(
        BACKUP,
        [
            "restore",
            "--root",
            str(restored_root),
            "--runtime-dir",
            str(tmp_path / "restored-runtime"),
            "--from",
            str(archive),
        ],
        env=env,
    )
    assert missing_root.returncode != 0 and "原始资料目录" in missing_root.stderr
    target_source = tmp_path / "restored-source"
    target_source.mkdir()
    restored = run_tool(
        BACKUP,
        [
            "restore",
            "--root",
            str(restored_root),
            "--runtime-dir",
            str(tmp_path / "restored-runtime"),
            "--source-root",
            str(target_source),
            "--from",
            str(archive),
        ],
        env=env,
    )
    assert restored.returncode == 0, restored.stderr
    assert (target_source / identity / "0123456789abcdef.pdf").read_bytes() == original.read_bytes()
    other_source = tmp_path / "other-source"
    (other_source / identity).mkdir(parents=True)
    conflicting = other_source / identity / "0123456789abcdef.pdf"
    conflicting.write_bytes(b"different bytes\n")
    conflict = run_tool(
        BACKUP,
        [
            "restore",
            "--root",
            str(tmp_path / "restored-2"),
            "--runtime-dir",
            str(tmp_path / "restored-runtime-2"),
            "--source-root",
            str(other_source),
            "--from",
            str(archive),
        ],
        env=env,
    )
    assert conflict.returncode != 0
    assert "原始资料已存在且内容不同" in conflict.stderr
    assert conflicting.read_bytes() == b"different bytes\n"
    assert not (tmp_path / "restored-2" / "topics/synthetic-library").exists()
