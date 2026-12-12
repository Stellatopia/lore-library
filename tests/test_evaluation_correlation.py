"""Candidate CP2: actual served operation correlation using existing real dependencies."""

import json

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
