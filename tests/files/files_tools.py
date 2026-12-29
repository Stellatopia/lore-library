"""Helpers of the tests of the ``files`` storage (LL-L2d-1a): a service started on a temporary
library root and runtime directory, and the service as a process of its own.

A service in a test is given its root and its runtime directory as parameters of ``create_app()``,
never through the environment: no test changes a variable. Only the tests that start
``python -m lore_library`` set variables, and only in the environment of that process.
"""

import fcntl
import hashlib
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from library_tools import code_repository

from lore_library.app import create_app
from lore_library.config import FILES

CHECKOUT = Path(__file__).resolve().parents[2]  # ``python -m lore_library`` is run from here


# -- a service in this process ---------------------------------------------------------------


def no_database(monkeypatch):
    """Fail the test as soon as anything connects to PostgreSQL: the ``files`` storage never does."""
    monkeypatch.setattr(
        psycopg,
        "connect",
        lambda *arguments, **options: pytest.fail("the files storage reached the database"),
    )


def library_root(tmp_path):
    return tmp_path / "libraries"


def runtime_dir(tmp_path):
    return tmp_path / "runtime"


@contextmanager
def service(monkeypatch, tmp_path, **overrides):
    """A started service: a ``TestClient`` that has entered the startup of ``create_app()``, on an
    empty temporary library root and a temporary runtime directory. ``overrides`` replace what is
    passed to ``create_app()``."""
    no_database(monkeypatch)
    library_root(tmp_path).mkdir(exist_ok=True)
    settings = {
        "storage": FILES,
        "library_root": library_root(tmp_path),
        "runtime_dir": runtime_dir(tmp_path),
    }
    with TestClient(create_app(**{**settings, **overrides})) as client:
        yield client


@pytest.fixture
def files_client(tmp_path, monkeypatch):
    """A started service under ``files``: ``client.app.state`` holds its ``hub`` and its
    ``libraries``."""
    with service(monkeypatch, tmp_path) as client:
        yield client


# -- a library root that is not one, or is where it must not be --------------------------------


def in_checkout(tmp_path):
    """A library root made inside a code checkout."""
    root = code_repository(tmp_path / "checkout") / "libraries"
    root.mkdir()
    return root


def through_link(tmp_path):
    """A library root reached through a symbolic link: ``link`` stands for ``real``."""
    real = tmp_path / "real"
    (real / "libraries").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    return tmp_path / "link" / "libraries"


def not_a_root(tmp_path):
    """A library root that holds something and is not laid out as one."""
    root = library_root(tmp_path)
    root.mkdir()
    (root / "notes.txt").write_text("kept by hand\n", encoding="utf-8")
    return root


# -- the service as a process ------------------------------------------------------------------


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def environment(**variables):
    """The environment of a service process: this one's, without any ``LORE_LIBRARY_*`` variable,
    and ``variables``."""
    kept = {name: value for name, value in os.environ.items() if not name.startswith("LORE_LIBRARY_")}
    return {**kept, **variables}


def service_environment(*, root=None, runtime_dir=None, port=None):
    """The variables of a service under ``files``, on loopback. What is not given is not set."""
    return environment(
        LORE_LIBRARY_STORAGE="files",
        LORE_LIBRARY_HOST="127.0.0.1",
        LORE_LIBRARY_PORT=str(port or free_port()),
        **({"LORE_LIBRARY_ROOT": str(root)} if root is not None else {}),
        **({"LORE_LIBRARY_RUNTIME_DIR": str(runtime_dir)} if runtime_dir is not None else {}),
    )


def run_service(variables):
    """``python -m lore_library`` once, until it ends."""
    return subprocess.run(
        [sys.executable, "-m", "lore_library"],
        cwd=CHECKOUT,
        env=variables,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def refusal(output):
    """The reasons the service printed for not starting, one per line that says so."""
    prefix = "Service startup refused: "
    return [line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix)]


class Running:
    """``python -m lore_library`` as a process of its own, started and stopped by the test."""

    def __init__(self, variables):
        self.port = int(variables["LORE_LIBRARY_PORT"])
        self.variables = variables

    def __enter__(self):
        self.process = subprocess.Popen(
            [sys.executable, "-m", "lore_library"],
            cwd=CHECKOUT,
            env=self.variables,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 60
        while True:
            if self.process.poll() is not None:
                _, error = self.process.communicate()
                raise AssertionError(f"the service ended before it answered:\n{error}")
            try:
                if self.get("/openapi.json").status_code == 200:
                    return self
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                self.process.kill()
                raise AssertionError("the service did not answer within 60 seconds")
            time.sleep(0.1)

    def get(self, path):
        return httpx.get(f"http://127.0.0.1:{self.port}{path}", timeout=10)

    def __exit__(self, *_exception):
        self.process.terminate()
        self.process.communicate(timeout=30)


def lock_file(runtime_dir, root):
    """The file that holds the lock of the library root ``root``: below the runtime directory, named
    by the root."""
    return runtime_dir / "locks" / f"{hashlib.sha256(str(root).encode()).hexdigest()}.lock"


@contextmanager
def holding(runtime_dir, root):
    """Hold the lock of the library root ``root``, as another service process would."""
    path = lock_file(runtime_dir, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def lock_is_free(runtime_dir, root):
    """Whether the lock of the library root can be taken now."""
    try:
        with holding(runtime_dir, root):
            return True
    except BlockingIOError:
        return False
