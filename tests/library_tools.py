"""Helpers of the on-disk library tests (LL-L2a): real Git, a deterministic clock, an observed state.

The tests run Git themselves only to build fixtures and to inspect what a library looks like from
outside. Every such command names its own committer, so nothing depends on the machine's Git
configuration, and none takes an optional lock or rewrites the index it reads.
"""

import hashlib
import os
import subprocess
from datetime import UTC, datetime, timedelta
from itertools import count

TEST_COMMITTER = ("Library Test", "library-test@example.invalid")
DOT_DIRECTORIES = {".git", ".lore"}


def clock():
    """A clock one second apart per call: every write has its own, reproducible time."""
    ticks = count()
    return lambda: datetime(2026, 12, 19, 8, 0, tzinfo=UTC) + timedelta(seconds=next(ticks))


def article(filename, text, *, title="Title", citations=3, unverified=0):
    return {
        "filename": filename,
        "title": title,
        "content": text,
        "citations": citations,
        "unverified": unverified,
    }


def git(*arguments, cwd):
    """One Git command of a test, outside the product code; returns its standard output."""
    command = [
        "git",
        "-C",
        str(cwd),
        "-c",
        f"user.name={TEST_COMMITTER[0]}",
        "-c",
        f"user.email={TEST_COMMITTER[1]}",
        "-c",
        "commit.gpgsign=false",
        *arguments,
    ]
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    result = subprocess.run(command, env=environment, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def code_repository(path):
    """A repository that stands for a code checkout: the place a library must never be."""
    path.mkdir()
    git("init", "--quiet", "--initial-branch=main", cwd=path)
    return path


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tree(path):
    """Every entry below ``path`` with its mode, kind and bytes; a link is recorded, not followed."""
    found = {}
    for current in sorted(path.rglob("*")):
        relative = str(current.relative_to(path))
        mode = oct(current.lstat().st_mode)
        if current.is_symlink():
            found[relative] = (mode, "link", os.readlink(current))
        elif current.is_dir():
            found[relative] = (mode, "directory", None)
        else:
            found[relative] = (mode, "file", sha256(current.read_bytes()))
    return found


def state(path):
    """What anyone can observe of a library: work tree, index, history, references, Git's own status."""
    files = {
        name: entry for name, entry in tree(path).items() if name.split(os.sep)[0] not in DOT_DIRECTORIES
    }
    index = path / ".git" / "index"
    return {
        "files": files,
        "index": index.read_bytes() if index.exists() else None,
        "head": git("rev-parse", "HEAD", cwd=path).strip(),
        "commits": git("rev-list", "--all", "--count", cwd=path).strip(),
        "references": git("for-each-ref", "--format=%(refname) %(objectname)", cwd=path),
        "status": git("status", "--porcelain", "--untracked-files=all", cwd=path),
    }
