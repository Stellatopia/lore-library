"""Candidate CP2: actual served operation correlation using existing real dependencies."""

import json
import threading
import uuid

import pytest
from pipeline import (
    answer_step,
    article,
    article_step,
    ask,
    cite,
    generate,
    plan_step,
    prepared,
    read_step,
    ref,
    topic,
)

from lore_library.knowledge import service as service_module

pytestmark = pytest.mark.usefixtures("fresh")


def read_record(rig, library_id, response):
    assert response["evidence_status"] == "available"
    operation_id = response["operation_id"]
    path = rig.runtime / "evidence" / "v1" / library_id / f"{operation_id}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["operation_id"] == operation_id
    assert record["library_id"] == library_id
    return record


def test_generate_and_ask_correlate_actual_turns_without_exposing_content(rig, fake):
    library, (policy, _) = prepared(rig)
    library_id = library["id"]
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generated = generate(rig, library_id)
    assert generated["published"] is True
    operation = read_record(rig, library_id, generated)
    assert operation["kind"] == "generate" and operation["outcome"] == "complete"
    assert [run["purpose"] for run in operation["turns"]] == ["plan", "article"]
    assert len({run["run_id"] for run in operation["turns"]}) == 2

    question = "QA-SENTINEL what is the limit?"
    fake.script("ask", read_step(ref(policy, 4)) + answer_step("2500 USD", ref(policy, 4)))
    result = ask(rig, library_id, question)
    assert result["grounding_status"] == "grounded"
    answered = read_record(rig, library_id, result)
    assert answered["kind"] == "ask" and answered["outcome"] == "grounded"
    assert len(answered["turns"]) == 1
    assert answered["operation_id"] != operation["operation_id"]
    assert "QA-SENTINEL" not in json.dumps(answered)
    assert "2500 USD" not in json.dumps(answered)


def test_unavailable_evidence_does_not_undo_publication(rigs, fake):
    rig = rigs("evidence-write-refusal")
    library, (policy, _) = prepared(rig)
    library_id = library["id"]
    evidence_root = rig.runtime / "evidence"
    evidence_root.write_text("operator-owned obstruction", encoding="utf-8")
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generated = generate(rig, library_id)
    assert generated["published"] is True and generated["status"] == "complete"
    assert generated["evidence_status"] == "unavailable"
    assert generated["operation_id"]
    assert rig.c.get(rig.url(library_id) + "/wiki").json()["items"]
    assert evidence_root.read_text(encoding="utf-8") == "operator-owned obstruction"


def test_turn_identity_is_allocated_per_logical_turn_with_retry_parents():
    """COR-01: a retry references its own preceding attempt; another article starts at attempt 1."""
    from lore_library.knowledge import service as service_module

    operation = service_module._Operation(
        "10000000-0000-4000-8000-000000000001", "generate", 0.0, {"name": "opencode"}
    )
    names = ("wiki-01-rules-a1", "wiki-01-rules-a2", "wiki-02-owner-a1")
    turns = []
    for name in names:
        purpose = service_module._turn_purpose(name, "generate")
        turn = operation.begin(purpose, service_module._turn_key(name), 0.0, "2026-01-01T00:00:00Z")
        operation.complete(turn, 0.0, {"finish_reason": "stop", "ok": True, "steps": 1, "tool_calls": 0})
        turns.append(turn)
    assert [turn["attempt"] for turn in turns] == [1, 2, 1]
    assert turns[1]["previous_run_id"] == turns[0]["run_id"] != turns[2]["run_id"]
    assert turns[0]["previous_run_id"] is None and turns[2]["previous_run_id"] is None
    assert len({turn["run_id"] for turn in turns}) == 3


def test_ranked_unit_identity_changes_with_the_article_bytes():
    """CAP-02: the same filename and range over changed bytes is a different ranked unit."""
    from lore_library.evaluation import capture as capture_adapter
    from lore_library.knowledge.service import KnowledgeService

    hit = {
        "document": {"filename": "01-rules.md", "start_line": 2, "end_line": 3},
        "original_rank": 1,
        "score": {"value": 1.0, "semantics": "bm25"},
        "mapping_status": "mapped",
        "source_refs": [],
    }
    first = capture_adapter.build_snapshot([{"filename": "01-rules.md", "content": "Limit: 12\n"}])
    second = capture_adapter.build_snapshot([{"filename": "01-rules.md", "content": "Limit: 25\n"}])

    def unit(snapshot):
        return KnowledgeService._retrieval(None, "limit", 5, snapshot, [hit])["hits"]["items"][0]["unit_id"]

    assert unit(first) != unit(second)
    digest = next(a["content_sha256"] for a in first["articles"])
    assert unit(first) == f"{first['snapshot_sha256']}:01-rules.md:{digest}:2:3"


def test_admitted_adapter_failure_is_finalized(tmp_path):
    """COR-02: an admitted run whose adapter raises ends in a failed record; nothing is masked.

    The failure is injected at the adapter seam of the service object itself: the served rig runs in
    a subprocess, where an in-process monkeypatch cannot be seen.
    """
    from types import SimpleNamespace
    from unittest import mock

    from lore_library.knowledge import opencode
    from lore_library.knowledge.service import KnowledgeService
    from lore_library.problems import Problem

    service = object.__new__(KnowledgeService)
    service.settings = SimpleNamespace(
        capture=None, runtime_dir=tmp_path, model="test/model", variant="", output_limit=None
    )
    service.repo = service.store = None
    service._run_lock, service._index_lock = threading.Lock(), threading.Lock()
    service.sessions, service._drafts, service._reads = {}, {}, {}
    begun = {}

    def refused(settings, session, prompt, name, *_key):
        begun["run_id"] = session.operation.turns[-1]["run_id"]
        raise OSError("adapter refused before any trace")

    with (
        mock.patch.object(service, "require_model"),
        mock.patch.object(service, "require_library"),
        mock.patch.object(service, "_keep"),
        mock.patch.object(opencode, "prepare"),
        mock.patch.object(opencode, "run", side_effect=refused),
        mock.patch.object(service_module.sources, "library_sources", return_value=[{"id": "s"}]),
        mock.patch.object(service_module.sources, "require_store"),
    ):
        with pytest.raises(Problem) as raised:
            service.generate(uuid.uuid4())
        assert not service._run_lock.locked()  # the session was released
    problem = raised.value
    assert problem.kind == "runtime-unavailable"  # the original exception, not masked
    body = json.loads(problem.response().body)
    assert body["status"] == 503 and body["evidence_status"] == "available"
    assert set(body) == {"type", "title", "status", "operation_id", "evidence_status"}
    records = sorted((tmp_path / "evidence" / "v1").glob("*/*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["operation_id"] == body["operation_id"]
    assert record["kind"] == "generate" and record["outcome"] == "failed"
    assert record["problem_type"] == "urn:lorelibrary:problem:runtime-unavailable"
    assert [(t["launched"], t["outcome"], t["purpose"]) for t in record["turns"]] == [
        (True, "unknown", "plan")
    ]
    assert record["turns"][0]["run_id"] == begun["run_id"]  # the identity existed before invocation
