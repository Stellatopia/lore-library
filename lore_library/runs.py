"""The run records (LL-L4b-1): one file per compile, search, ask or network rebuild, below the
runtime directory and never in a library. Other Issues call this module; they do not change how
it reads and writes.

A record is what the operation answers, plus ``kind``, ``run_id``, ``started_at``, ``ended_at``
and ``calls``. It is written once, at the end: a process stopped in the middle leaves no file.
At most ``KEPT`` records of one kind are kept, the oldest removed by the time their files were
last changed.
"""

import json
import logging
import os
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

KINDS = ("compile", "search", "ask", "network-rebuild")
KEPT = 500
RUNS = "runs"

LOGGER = logging.getLogger(__name__)


def _instant(clock=None):
    """Now, UTC, as the records write it: ISO 8601 to the second, ending in ``Z``."""
    moment = (clock or (lambda: datetime.now(UTC)))().astimezone(UTC)
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_run(runtime_dir, kind, library_id, clock=None):
    """A run of ``kind`` on the library ``library_id``, not yet written. The service makes the id,
    a UUID v4, and reads the clock it is given instead of the system one."""
    if kind not in KINDS:
        raise ValueError(f"a kind of a run is one of {', '.join(KINDS)}")
    return Run(Path(runtime_dir), kind, str(uuid.uuid4()), str(library_id), _instant(clock), clock)


def read_run(runtime_dir, run_id):
    """The record whose id is ``run_id``, or None when there is none."""
    directory = Path(runtime_dir) / RUNS
    try:
        held = sorted(directory.glob(f"*-{run_id}.json"))
    except OSError:
        return None
    if len(held) != 1:
        return None
    try:
        return json.loads(held[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _prune(directory, kind, most):
    """Leave at most ``most`` files of ``kind`` in ``directory``, by the time each was changed.

    A file that another request's prune removes while this one lists, times or unlinks it costs
    its own place alone: it is skipped, the rest are kept as they were.
    """
    held = []
    for path in directory.glob(f"{kind}-*.json"):
        try:
            if not path.is_file():
                continue
            held.append((path.stat().st_mtime, path))
        except OSError:
            continue
    held.sort(key=lambda pair: pair[0], reverse=True)
    for _, path in held[most:]:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            continue


class Run:
    """One run, held in memory until it ends: the record is written once, by ``finish``."""

    def __init__(self, runtime_dir, kind, run_id, library_id, started_at, clock=None):
        self.runtime_dir = runtime_dir
        self.kind = kind
        self.run_id = run_id
        self.library_id = library_id
        self.started_at = started_at
        self._clock = clock
        self._calls = []

    def add_call(self, record: Mapping[str, object]) -> None:
        """One call of the model, in the order they happen."""
        self._calls.append(dict(record))

    def finish(self, fields: Mapping[str, object]) -> dict:
        """Write the record and return it as it is on disk."""
        record = {
            **fields,
            "kind": self.kind,
            "run_id": self.run_id,
            "library_id": self.library_id,
            "started_at": self.started_at,
            "ended_at": _instant(self._clock),
            "calls": self._calls,
        }
        directory = self.runtime_dir / RUNS
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.kind}-{self.run_id}.json"
        temporary = path.with_suffix(".json.partial")
        temporary.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        try:
            _prune(directory, self.kind, KEPT)
        except OSError as error:
            LOGGER.warning("pruning %s failed, the record is kept all the same: %s", directory, error)
        return record
