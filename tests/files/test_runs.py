"""The run records (LL-L4b-1): written once at the end of a run, read by ``GET /v1/runs/{run_id}``,
at most 500 of one kind. Real files in the runtime directory of a test, no model.
"""

import json

import pytest

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest
from lore_library.runs import KEPT, new_run, read_run

RUNS = "/v1/runs/{run_id}"


class stopped_clock:
    """A clock that does not move: a test says when now is."""

    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


def test_a_record_is_written_once_at_the_end_and_read_back(tmp_path):
    from datetime import UTC, datetime

    moment = datetime(2026, 12, 20, 5, 40, 19, tzinfo=UTC)
    run = new_run(tmp_path, "compile", "library-1", clock=stopped_clock(moment))
    run.add_call({"model": "test", "prompt_chars": 120, "answer": "{}"})
    record = run.finish({"status": "completed", "articles": []})
    assert record["started_at"] == "2026-12-20T05:40:19Z"
    assert record["ended_at"] == "2026-12-20T05:40:19Z"
    assert record["calls"] == [{"model": "test", "prompt_chars": 120, "answer": "{}"}]
    written = json.loads((tmp_path / "runs" / f"compile-{record['run_id']}.json").read_text("utf-8"))
    assert written == record
    assert read_run(tmp_path, record["run_id"]) == record


def test_a_run_that_never_finishes_writes_nothing(tmp_path):
    new_run(tmp_path, "search", "library-1")
    assert read_run(tmp_path, "3f2504e0-4f89-41d3-9a0c-0305e82c3301") is None


def test_a_kind_is_one_of_the_four(tmp_path):
    with pytest.raises(ValueError):
        new_run(tmp_path, "publish", "library-1")


def test_the_oldest_of_more_than_500_of_one_kind_are_removed(tmp_path):
    ids = []
    for number in range(KEPT + 1):
        run = new_run(tmp_path, "ask", "library-1")
        record = run.finish({"number": number})
        ids.append(record["run_id"])
    assert read_run(tmp_path, ids[0]) is None  # the first one is gone
    assert read_run(tmp_path, ids[-1]) is not None  # the last one is kept
    assert len(list((tmp_path / "runs").glob("ask-*.json"))) == KEPT
    # another kind is not touched by the pruning of this one
    other = new_run(tmp_path, "compile", "library-1").finish({})
    assert read_run(tmp_path, other["run_id"]) is not None


def test_the_service_reads_a_record_and_says_404_for_one_it_has_not(files_client):
    run = new_run(files_client.app.state.runtime_dir, "compile", "library-1")
    record = run.finish({"status": "completed"})
    response = files_client.get(RUNS.format(run_id=record["run_id"]))
    assert response.status_code == 200
    assert response.json() == record
    missing = files_client.get(RUNS.format(run_id="3f2504e0-4f89-41d3-9a0c-0305e82c3301"))
    assert missing.status_code == 404
    assert missing.json()["type"].endswith("run-not-found")
