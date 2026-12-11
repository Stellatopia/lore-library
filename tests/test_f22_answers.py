"""LL-F22 evidence-grounded answers (CP2 T07; ASK-01/02).

A reference is grounded only when the active ask session actually read those original lines
through the source boundary and the reference resolves against the immutable source. Mechanical
read-and-resolve evidence is what is tested here; it is not semantic entailment.
"""

import json
from hashlib import sha256
from uuid import uuid4

import pytest
from pipeline import (
    KIND,
    POLICY,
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
    search_step,
    topic,
)

from conftest import assert_problem

pytestmark = pytest.mark.usefixtures("fresh")
CLAIM = "ZZCLAIM the limit is 2,500 USD."
QUESTION = "What is the limit?"


def canonical(library, source, start, end):
    return {
        "library_id": library["id"],
        "source_id": source["id"],
        "version": 1,
        "filename": source["filename"],
        "start_line": start,
        "end_line": end,
        "content_sha256": sha256(POLICY).hexdigest(),
    }


def indexed(rig, fake):
    """A library with one indexed article and the retrieval step of every ask already scripted."""
    library, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generate(rig, library["id"])
    fake.clear()
    return library, policy


def ask_with(rig, fake, library, *steps):
    fake.script("ask", list(steps))
    return ask(rig, library["id"], QUESTION)


def test_grounded_answer_returns_the_canonical_references_it_read(rig, fake):
    library, policy = indexed(rig, fake)
    found = search_step("limit")
    result = ask_with(
        rig, fake, library, *found, *read_step(ref(policy, 4)), *answer_step(CLAIM, ref(policy, 4))
    )
    assert result["grounding_status"] == "grounded" and result["run_ok"] is True
    assert result["question"] == QUESTION and CLAIM in result["answer"]
    assert result["references"] == [canonical(library, policy, 4, 4)]
    assert result["model_calls"] >= 1 and isinstance(result["usage"], dict)
    calls = [entry["path"] for entry in fake.calls()]
    assert calls.index("/search") < calls.index("/resolve")  # retrieval, then original-source access


@pytest.mark.parametrize(
    "kind",
    [
        "unread_but_resolvable",
        "partly_read",
        "malformed_refs",
        "no_refs_marker",
        "refs_not_objects",
        "failed_read",
    ],
)
def test_references_that_were_not_successfully_read_cannot_be_grounded(rig, fake, kind):
    library, policy = indexed(rig, fake)
    read = read_step(ref(policy, 4))
    text = f"{CLAIM}\n\nREFS: "
    steps = {
        "unread_but_resolvable": [
            *search_step("limit"),
            *read,
            {"text": text + json.dumps([ref(policy, 3)])},
        ],
        "partly_read": [
            *search_step("limit"),
            *read,
            {"text": text + json.dumps([ref(policy, 4), ref(policy, 3)])},
        ],
        "malformed_refs": [*search_step("limit"), *read, {"text": text + "[{not json"}],
        "no_refs_marker": [*search_step("limit"), *read, {"text": CLAIM}],
        "refs_not_objects": [*search_step("limit"), *read, {"text": text + '["POL-001"]'}],
        "failed_read": [
            *search_step("limit"),
            *read_step(ref(policy, 9)),
            {"text": text + json.dumps([ref(policy, 9)])},
        ],
    }[kind]
    result = ask_with(rig, fake, library, *steps)
    assert result["grounding_status"] == "insufficient_evidence", result
    assert result["run_ok"] is True and result["references"] == []
    assert "ZZCLAIM" not in result["answer"] and result["answer"].strip()  # explicit, not the claim


@pytest.mark.parametrize(
    "reads,claims,expected",
    [
        ([("1-2",), ("4-5",)], [("4-5",), ("2-2",), ("1-2",)], "grounded"),
        ([("3-3",), ("4-5",)], [("3-5",)], "grounded"),  # adjacent reads cover the claimed range together
        ([("1-2",)], [("5-5",)], "insufficient_evidence"),
        ([("4-4",)], [("4-6",)], "insufficient_evidence"),
        ([], [("4-4",)], "insufficient_evidence"),
    ],
)
def test_claimed_ranges_must_be_wholly_covered_by_successful_reads(rig, fake, reads, claims, expected):
    library, policy = indexed(rig, fake)

    def ranged(item):
        start, end = item[0].split("-")
        return ref(policy, int(start), int(end))

    result = ask_with(
        rig,
        fake,
        library,
        *search_step("limit"),
        *read_step(*(ranged(item) for item in reads)),
        *answer_step(CLAIM, *(ranged(item) for item in claims)),
    )
    assert result["grounding_status"] == expected, result
    if expected == "grounded":
        assert result["references"] == [
            canonical(library, policy, ranged(item)["start_line"], ranged(item)["end_line"])
            for item in claims
        ]
    else:
        assert result["references"] == [] and "ZZCLAIM" not in result["answer"]


@pytest.mark.parametrize("ending", ["crash", "exit", "error_event", "length"])
def test_failed_execution_is_reported_failed_without_generated_text(rig, fake, ending):
    library, policy = indexed(rig, fake)
    read = read_step(ref(policy, 4))
    endings = {
        "crash": [{"text": f"Partial {CLAIM}"}, {"crash": 3}],
        "exit": [{"text": f"{CLAIM}\n\nREFS: {json.dumps([ref(policy, 4)])}"}, {"exit": 1}],
        "error_event": [
            {"events": [{"type": "error", "error": {"message": "provider refused"}}]},
            {"text": f"{CLAIM}\n\nREFS: {json.dumps([ref(policy, 4)])}"},
        ],
    }
    if ending == "length":
        fake.script(
            "ask",
            {
                "actions": [*search_step("limit"), *read, *answer_step(CLAIM, ref(policy, 4))],
                "reason": "length",
            },
        )
        result = ask(rig, library["id"], QUESTION)
        calls = fake.calls("/resolve")
        assert len(calls) == 1 and calls[0]["status"] == 200
        assert calls[0]["response"]["status"] == "resolved"
        assert calls[0]["response"]["source_id"] == policy["id"]
        runs = rig.runtime / "opencode" / "runs"
        log = max(runs.glob("*_ask.jsonl"), key=lambda path: path.stat().st_mtime_ns)  # this ask
        events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert events[-1]["type"] == "step_finish" and events[-1]["part"]["reason"] == "length"
        assert any(event["type"] == "text" and CLAIM in event["part"]["text"] for event in events)
    else:
        result = ask_with(rig, fake, library, *search_step("limit"), *read, *endings[ending])
    assert result["grounding_status"] == "failed" and result["run_ok"] is False
    assert result["references"] == [] and "ZZCLAIM" not in result["answer"]
    assert result["answer"].strip()  # an explicit failure statement


def test_an_answer_without_evidence_is_insufficient_not_grounded(rig, fake):
    library, _ = indexed(rig, fake)
    result = ask_with(
        rig, fake, library, *search_step("limit"), {"text": "The material does not state this.\n\nREFS: []"}
    )
    assert result["grounding_status"] == "insufficient_evidence" and result["run_ok"] is True
    assert result["references"] == []


def test_foreign_or_stale_references_cannot_be_grounded(rig, fake):
    library, policy = indexed(rig, fake)
    other = rig.library()
    foreign = rig.upload(other["id"], "POL-001.md", POLICY)
    for claimed in (ref(foreign, 4), ref(policy, 4, content_sha256="0" * 64), ref(policy, 4, version=2)):
        fake.clear()
        result = ask_with(
            rig, fake, library, *search_step("limit"), *read_step(claimed), *answer_step(CLAIM, claimed)
        )
        assert result["grounding_status"] == "insufficient_evidence", (claimed, result)
        assert result["references"] == [] and "ZZCLAIM" not in result["answer"]


def test_ask_requires_an_active_library_with_a_current_index_and_a_valid_question(rig, fake):
    library, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    url = rig.url(library["id"])
    assert_problem(rig.c.post(url + "/ask", json={"question": QUESTION}), 409, KIND + "index-missing")
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generate(rig, library["id"])
    fake.clear()
    assert_problem(
        rig.c.post(rig.url(str(uuid4())) + "/ask", json={"question": QUESTION}),
        404,
        KIND + "library-not-found",
    )
    for body in (
        {"question": ""},
        {"question": "  "},
        {"question": 1},
        {"question": "x" * 2001},
        {"question": "q", "top_k": 1},
        {},
        [],
    ):
        assert_problem(rig.c.post(url + "/ask", json=body), 422, KIND + "invalid-input")
    assert rig.c.post(url + "/archive", headers={"If-Match": '"1"'}).status_code == 200
    assert_problem(rig.c.post(url + "/ask", json={"question": QUESTION}), 409, KIND + "library-archived")
    assert fake.titles() == []  # no model run was started for a rejected request
