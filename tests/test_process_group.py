"""Whether an owned process group still has a running member (lore-library#129).

The tests start real processes in a process group of their own. They need neither ``/proc`` nor a
model: on Linux the answer comes from ``/proc``, on macOS from ``ps``. Every real-process test also
runs with the ``ps`` path forced, so both paths are exercised wherever ``ps`` is installed.

No test signals the process group of the test runner: each group is created by the test that
signals it, with ``start_new_session``.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from lore_library.knowledge import opencode

SLEEP = "import time; time.sleep(60)"
LIMIT = 10  # seconds a test gives a process to reach the state it needs
NOWHERE = Path("/nonexistent/proc/self/stat")


@pytest.fixture(params=["this system", "ps"])
def source(request, monkeypatch):
    """Where the answer comes from: what this system has, or ``ps`` even where ``/proc`` exists."""
    if request.param == "ps":
        if shutil.which("ps") is None:
            pytest.skip("ps is not installed here: the ps path is NOT TESTED on this system")
        monkeypatch.setattr(opencode, "PROC_STAT", NOWHERE)
    return request.param


def start(code):
    """A process that leads a session and a process group of its own; the group is named by its pid."""
    return subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def end(proc):
    """Stop whatever is left of the group the test created, then reap its leader.

    macOS refuses a signal to a group whose only member is a zombie; there is nothing left to stop then.
    """
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=LIMIT)
    proc.stdout.close()


def settles(proc, expected):
    """The answer for this group once it is ``expected``, or the last answer if it never is."""
    deadline, last = time.monotonic() + LIMIT, None
    while time.monotonic() < deadline:
        last = opencode._group_alive(str(proc.pid))
        if last is expected:
            return last
        time.sleep(0.05)
    return last


def test_a_group_with_a_running_leader_is_alive(source):
    proc = start(SLEEP)
    try:
        assert opencode._group_alive(str(proc.pid)) is True
    finally:
        end(proc)


def test_a_group_with_a_running_descendant_is_alive(source):
    """The leader has exited; a child it left behind keeps its group alive."""
    proc = start(
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {SLEEP!r}])\n"
        "print('started', flush=True)\n"
    )
    try:
        assert proc.stdout.readline() == b"started\n"
        proc.wait(timeout=LIMIT)  # the leader is reaped; the child stays in the group, orphaned
        assert opencode._group_alive(str(proc.pid)) is True
    finally:
        end(proc)


def test_a_group_whose_members_exited_is_not_alive(source):
    proc = start("pass")
    proc.wait(timeout=LIMIT)
    proc.stdout.close()
    assert opencode._group_alive(str(proc.pid)) is False


def test_a_zombie_member_is_not_counted_as_running(source):
    """The leader has exited and nobody reaped it: it is still listed, with state Z, and does not count."""
    proc = start("pass")
    try:
        assert proc.stdout.read() == b""  # end of its output: the leader is on its way out
        assert settles(proc, False) is False
        assert opencode._group_alive(str(proc.pid)) is False
        assert proc.returncode is None  # nobody reaped it while it was asked about
    finally:
        end(proc)


@pytest.mark.parametrize(
    "listing, alive",
    [
        ("  4242 Ss\n  4242 S+\n", True),  # macOS: a state letter with modifiers
        ("  4242 Z+\n", False),  # macOS: a zombie
        ("   4242 S\n", True),  # Linux
        ("   4242 Z\n", False),  # Linux: a zombie
        ("  4242\n", True),  # no state reported: it counts as running
        ("  42420 S\n 14242 R\n", False),  # only the whole number names the group
        ("", False),
    ],
)
def test_the_ps_listing_names_the_running_members(listing, alive):
    assert opencode._running_in_ps(listing, "4242") is alive


@pytest.fixture
def ps_on_path(tmp_path, monkeypatch):
    """A stand-in for ``ps`` first on PATH; it writes the arguments it was given and what it printed."""
    calls = tmp_path / "calls"

    def install(body):
        script = tmp_path / "ps"
        script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > "{calls}"\n{body}\n', encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path))
        return calls

    return install


def test_ps_is_asked_for_every_process_with_its_group_and_state(ps_on_path, monkeypatch):
    calls = ps_on_path('printf "  7777 Ss\\n  9999 Z+\\n  8888 I\\n"')
    assert opencode._group_alive_ps("7777") is True
    assert opencode._group_alive_ps("9999") is False
    assert opencode._group_alive_ps("8888") is True  # idle is a running state
    assert calls.read_text(encoding="utf-8") == "-axo pgid=,stat=\n"


def test_a_failing_ps_leaves_the_group_alive(ps_on_path):
    ps_on_path("exit 3")
    assert opencode._group_alive_ps("4242") is True


def test_a_missing_ps_leaves_the_group_alive(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))  # no ps anywhere
    assert opencode._group_alive_ps("4242") is True


def test_the_answer_comes_from_proc_only_where_it_exists(monkeypatch):
    monkeypatch.setattr(opencode, "PROC_STAT", NOWHERE)
    monkeypatch.setattr(opencode, "_group_alive_ps", lambda group: "ps")
    monkeypatch.setattr(opencode, "_group_alive_proc", lambda group: "proc")
    assert opencode._group_alive("4242") == "ps"
    monkeypatch.setattr(opencode, "PROC_STAT", Path(__file__))  # anything that exists
    assert opencode._group_alive("4242") == "proc"
