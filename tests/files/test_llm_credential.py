"""``credential.read_key``: the key is what the command prints, the command sees only the
credential environment, and a command that fails leaves nothing of its output behind."""

import os
import sys
import time
import traceback
from types import SimpleNamespace

import pytest
from llm_harness import FAKE_KEY

from lore_library.knowledge import credential
from lore_library.knowledge.credential import CREDENTIAL_ENV, read_key
from lore_library.knowledge.llm import UNAVAILABLE, ModelError

SENTINEL = "synthetic-sentinel-output"
BETWEEN_CONTROLS = b"\x1b[0m" + FAKE_KEY.encode() + b"\x7f"  # an escape before the key, a DEL after it


def shell(script):
    return ("/bin/sh", "-c", script)


def test_the_key_is_what_the_command_prints_without_the_whitespace_around_it():
    assert read_key(shell(f"printf '  %s\\n\\n' {FAKE_KEY}")) == FAKE_KEY


def test_the_command_gets_only_the_credential_environment(monkeypatch):
    for name in ("LORE_LIBRARY_UNRELATED_SECRET", "GH_TOKEN", "LORE_LIBRARY_LLM_BASE_URL"):
        monkeypatch.setenv(name, SENTINEL)

    def run(command, **keywords):
        assert set(keywords["env"]) <= set(CREDENTIAL_ENV)
        assert SENTINEL not in keywords["env"].values()
        return SimpleNamespace(stdout="synthetic-key\n")

    monkeypatch.setattr(credential.subprocess, "run", run)
    assert read_key(["/synthetic/command"], env=os.environ) == "synthetic-key"
    assert len(CREDENTIAL_ENV) == 11


def test_a_command_that_prints_the_environment_shows_no_other_variable(monkeypatch):
    for name in ("LORE_LIBRARY_UNRELATED_SECRET", "GH_TOKEN"):
        monkeypatch.setenv(name, SENTINEL)
    printed = read_key(shell("env | cut -d= -f1 | tr '\\n' ','"))
    assert SENTINEL not in printed


def test_the_environment_given_is_the_one_read():
    key = read_key(shell('printf %s "$HOME"'), env={"HOME": "/synthetic/home"})
    assert key == "/synthetic/home"


@pytest.mark.parametrize(
    "command, detail",
    [
        (["/nonexistent/command"], "credential command failed"),
        ((), "credential command failed"),
        (shell(f"echo {SENTINEL}; echo {SENTINEL} >&2; exit 3"), "credential command failed"),
        (shell("printf '  \\n '"), "credential command returned an empty key"),
        (shell(f"printf '%s\\n%s' {FAKE_KEY} {FAKE_KEY}"), "returned a key that is not one ASCII word"),
        # the interpreter, not the shell: which escapes printf knows differs between sh implementations
        ([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff')"], "not one ASCII word"),
        (shell(f"printf '{FAKE_KEY}\\textra'"), "returned a key that is not one ASCII word"),
        # the interpreter, not the shell: the key between an escape and a DEL
        (
            [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({BETWEEN_CONTROLS!r})"],
            "returned a key that is not one ASCII word",
        ),
    ],
    ids=[
        "missing",
        "none",
        "exit-3",
        "blank",
        "two-lines",
        "not-ascii",
        "inner-tab",
        "control-characters",
    ],
)
def test_a_key_that_cannot_be_used_raises_without_what_the_command_printed(command, detail):
    with pytest.raises(ModelError) as raised:
        read_key(command)
    assert raised.value.code == UNAVAILABLE
    assert raised.value.detail.endswith(detail)
    assert SENTINEL not in str(raised.value) and FAKE_KEY not in str(raised.value)


def test_a_failed_command_is_not_in_the_traceback_of_the_error():
    with pytest.raises(ModelError) as raised:
        read_key(shell(f"echo {SENTINEL}; echo {SENTINEL} >&2; exit 3"))
    error = raised.value
    printed = "".join(traceback.format_exception(error))
    assert SENTINEL not in printed
    assert printed.count("Traceback") == 1  # the command's own exception is not chained to the error
    assert "CalledProcessError" not in printed
    assert error.__cause__ is None and error.__suppress_context__


def test_a_command_that_does_not_answer_in_time_fails(monkeypatch):
    monkeypatch.setattr(credential, "CREDENTIAL_TIMEOUT", 0.3)
    started = time.monotonic()
    with pytest.raises(ModelError, match="credential command failed"):
        read_key(["/bin/sleep", "30"])
    assert time.monotonic() - started < 5
