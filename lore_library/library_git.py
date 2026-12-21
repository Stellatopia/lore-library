"""Git layer of a personal library: one local repository whose top level is the library directory (LL-L2a).

This is the only module that runs Git, and every command obeys the same rules:

- It names the library directory with ``-C``, and the repository found there must have that directory,
  and nothing above it, as its top level. A library is never created or opened inside another repository.
- The environment of the command carries no ``GIT_*`` variable of the caller: neither ``GIT_DIR``,
  ``GIT_WORK_TREE`` nor ``GIT_INDEX_FILE``, nor anything else that could redirect a command.
- Nothing of the machine's Git configuration is read. Global and system configuration are disabled,
  no hook is executed, commits are not signed and the committer is fixed.
- A path is taken literally: ``[``, ``*`` and ``?`` in a file name never stand for other files.
"""

import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

COMMITTER = ("LoreLibrary", "lore@localhost")
# Command-scope settings: they take precedence over every configuration file, the library's included.
COMMAND_CONFIG = {
    "core.hooksPath": os.devnull,  # a file: no hook can be found below it
    "commit.gpgsign": "false",
    "core.autocrlf": "false",  # original bytes are neither converted on add nor on checkout
    "user.name": COMMITTER[0],
    "user.email": COMMITTER[1],
}
TIMEOUT = 120  # seconds for one local command on a small repository
REVISION = re.compile(r"[0-9a-f]{4,40}")
BRANCH = "main"


class LibraryError(Exception):
    """A refusal or a failure of the on-disk library, named by a stable reason."""

    def __init__(self, reason, detail=""):
        self.reason = reason
        super().__init__(f"{reason}: {detail}" if detail else reason)


def utc_now():
    return datetime.now(UTC)


def _environment(instant):
    """The environment of one Git command: the caller's, without anything Git could read from it.

    ``instant`` is the time of the write the command belongs to; author and committer time of a
    commit are that time, so the commit and the record of the write name the same moment.
    """
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        LC_ALL="C",
        GIT_AUTHOR_NAME=COMMITTER[0],
        GIT_AUTHOR_EMAIL=COMMITTER[1],
        GIT_COMMITTER_NAME=COMMITTER[0],
        GIT_COMMITTER_EMAIL=COMMITTER[1],
    )
    if instant is not None:
        stamp = instant.astimezone(UTC).isoformat()
        environment.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    return environment


def _git(directory, arguments, instant=None, check=True):
    """``git -C <directory> --literal-pathspecs -c ... <arguments>`` under the rules of this module.

    Every path is taken literally, whatever is configured: ``[``, ``*`` and ``?`` in a file name
    never stand for other files.
    """
    command = ["git", "-C", str(directory), "--literal-pathspecs"]
    for name, value in COMMAND_CONFIG.items():
        command += ["-c", f"{name}={value}"]
    command += [str(argument) for argument in arguments]
    try:
        result = subprocess.run(
            command,
            env=_environment(instant),
            capture_output=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise LibraryError("git-unavailable", f"git {arguments[0]} did not finish") from None
    if check and result.returncode != 0:
        raise LibraryError(
            "git-failed", f"git {arguments[0]}: {result.stderr.decode(errors='replace').strip()}"
        )
    return result


def repository_toplevel(directory):
    """The top-level directory of the repository that contains ``directory``, or None outside any."""
    result = _git(directory, ["rev-parse", "--show-toplevel"], check=False)
    return os.path.realpath(result.stdout.decode().strip()) if result.returncode == 0 else None


def git_directory(directory):
    """The Git directory of the repository that contains ``directory``, or None outside any.

    Unlike the top level, it is found below a working tree and inside a ``.git`` directory itself, where
    Git names no top level.
    """
    result = _git(directory, ["rev-parse", "--absolute-git-dir"], check=False)
    return result.stdout.decode().strip() if result.returncode == 0 else None


def refuse_inside_repository(directory):
    """A library is never created or opened inside another repository: neither in its working tree nor
    in its Git directory (``.git``), where Git names no top level but still finds the repository."""
    parent = Path(directory)
    toplevel = repository_toplevel(parent)
    if toplevel is not None:
        raise LibraryError("library-inside-repository", f"{parent} is inside the repository {toplevel}")
    found = git_directory(parent)
    if found is not None:
        raise LibraryError("library-inside-repository", f"{parent} is inside the Git directory {found}")


class LibraryGit:
    """The Git commands of the library repository at ``directory``."""

    def __init__(self, directory, clock=None):
        self.directory = Path(directory)
        self.clock = clock or utc_now

    def command(self, arguments, instant=None, check=True):
        """One Git process: the single place a command of this repository is started."""
        return _git(self.directory, arguments, instant, check)

    def run(self, *arguments, check=True):
        """Stdout of one command as text; a failing command raises unless ``check`` is false."""
        return self.command(arguments, check=check).stdout.decode()

    def assert_toplevel(self):
        """The repository Git finds here has this directory, and nothing above it, as its top level."""
        found = repository_toplevel(self.directory)
        if found != str(self.directory.resolve()):
            raise LibraryError(
                "not-a-library-repository",
                f"Git names {found} as the top level of {self.directory}",
            )

    def init(self):
        self.run("init", "--quiet", f"--initial-branch={BRANCH}")

    def commit(self, message, paths, instant):
        """Commit exactly ``paths`` (added, modified or removed) at ``instant``; return the commit id.

        Anything staged for other paths stays staged and outside this commit.
        """
        pathspecs = [str(path) for path in paths]
        self.run("add", "--all", "--", *pathspecs)
        self.command(["commit", "--quiet", "--message", message, "--", *pathspecs], instant)
        return self._commit_id(message)

    def commit_all(self, message, instant):
        """Commit every change of the work tree and of the index at ``instant``; return the commit id,
        or None when there was nothing to commit.

        No path is named, so nothing can fail on a path that was deleted after it was staged, and
        whatever someone staged by hand is committed as well.
        """
        self.run("add", "--all")
        result = self.command(["commit", "--quiet", "--message", message], instant, check=False)
        if result.returncode != 0:
            if b"nothing to commit" in result.stdout + result.stderr:
                return None
            detail = result.stderr.decode(errors="replace").strip()
            raise LibraryError("git-failed", f"git commit: {detail}")
        return self._commit_id(message)

    def _commit_id(self, message):
        try:
            return self.head()
        except LibraryError:
            # The commit was asked for and Git did not refuse it: it may exist. Whoever rolls back
            # a failed write must not undo this one.
            raise LibraryError("commit-outcome-unknown", message) from None

    def head(self):
        return self.run("rev-parse", "HEAD").strip()

    def log(self):
        """Every commit, newest first: (id, committer time as ISO 8601, subject)."""
        # Split on the line feed alone: a name or a file name may hold U+2028 or another character
        # that ``str.splitlines`` cuts at, and it is part of the subject.
        lines = self.run("log", "--format=%H%x00%cI%x00%s").split("\n")
        return [tuple(line.split("\0")) for line in lines if line]

    def content(self, revision, path):
        """Exact bytes of ``path`` as stored in ``revision``."""
        if not REVISION.fullmatch(revision):
            raise LibraryError("invalid-revision", revision)
        return self.command(["show", f"{revision}:{path}"]).stdout

    def tracked(self, directory):
        """Paths below ``directory`` as HEAD holds them, unquoted and without line splitting."""
        listing = self.run("ls-tree", "-r", "-z", "--name-only", "HEAD", "--", directory)
        return [path for path in listing.split("\0") if path]

    def files(self, revision, directory):
        """Paths below ``directory`` as stored in ``revision``."""
        if not REVISION.fullmatch(revision):
            raise LibraryError("invalid-revision", revision)
        listing = self.run("ls-tree", "-r", "--name-only", revision, "--", directory)
        return [line for line in listing.splitlines() if line]
