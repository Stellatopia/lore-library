"""Bounded model failure handling and run traces (CP2 T08; RUN-02, PERF-01).

A step that ends at the output limit without saving, or saves nothing, must not be repeated with
the identical expensive prompt; attempts are bounded and the outcome is reported explicitly. Token
usage, finish reason and cache counters are reported separately where the runtime reports them.
"""

import pytest
from pipeline import article, article_step, cite, generate, plan_step, prepared, topic

pytestmark = pytest.mark.usefixtures("fresh")

LENGTH_STEP = {
    "actions": [],
    "reason": "length",
    "tokens": {"input": 1200, "output": 15, "reasoning": 32000, "cache": {"read": 800, "write": 0}},
}
STOP_STEP = {
    "actions": [],
    "reason": "stop",
    "tokens": {"input": 300, "output": 40, "reasoning": 10, "cache": {"read": 0, "write": 512}},
}


def test_run_traces_report_finish_reason_and_separate_usage(rig, fake):
    library, (policy, _) = prepared(rig)
    saved = dict(LENGTH_STEP, actions=plan_step(topic("rules", [policy])))
    fake.script("wiki-plan", saved)
    fake.script(
        "wiki-01-rules",
        dict(STOP_STEP, actions=article_step("01-rules.md", article("Rules", cite(policy, 4)))),
    )
    report = generate(rig, library["id"])
    runs = {run["name"]: run for run in report["runs"]}
    plan_run = runs["wiki-plan"]
    assert plan_run["finish_reason"] == "length"
    assert (plan_run["input_tokens"], plan_run["output_tokens"]) == (1200, 15)  # ordinary output only
    assert (plan_run["reasoning_tokens"], plan_run["cache_read_tokens"], plan_run["cache_write_tokens"]) == (
        32000,
        800,
        0,
    )
    article_runs = [run for name, run in runs.items() if name != "wiki-plan"]
    assert len(article_runs) == 1
    assert (article_runs[0]["input_tokens"], article_runs[0]["output_tokens"]) == (300, 40)
    assert article_runs[0]["reasoning_tokens"] == 10 and article_runs[0]["cache_write_tokens"] == 512
    assert article_runs[0]["finish_reason"] == "tool-calls"
    assert report["published"] is True and report["status"] == "complete"
    assert report["completed_count"] == report["planned_count"] == 1


@pytest.mark.parametrize("first_attempt", ["length", "stop"])
def test_no_write_failure_never_repeats_an_identical_expensive_prompt(rig, fake, first_attempt):
    library, (policy, _) = prepared(rig)
    dead = LENGTH_STEP if first_attempt == "length" else STOP_STEP
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script(
        "wiki-01-rules", dead, STOP_STEP, article_step("01-rules.md", article("Rules", cite(policy, 4)))
    )
    report = generate(rig, library["id"])
    prompts = [
        record["prompt_sha256"]
        for record in fake.observations()
        if record["title"].startswith("wiki-01-rules")
    ]
    assert len(prompts) == 3  # bounded: one recovery path, then one last attempt
    assert len(set(prompts)) == 3, "an unchanged prompt was repeated after a no-write failure"
    assert report["status"] == "complete" and report["published"] is True
    assert report["articles"][0]["attempts"] == 3


def test_attempts_are_bounded_and_the_missing_topic_is_reported(rig, fake):
    library, (policy, _) = prepared(rig)
    fake.script("wiki-plan", plan_step(topic("rules", [policy]), topic("limits", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    report = generate(rig, library["id"])
    attempts = [title for title in fake.titles() if title.startswith("wiki-02-limits")]
    assert 1 <= len(attempts) <= 3
    assert report["status"] == "incomplete" and report["published"] is False
    assert report["planned_count"] == 2 and report["completed_count"] == 1
    assert report["failure_reason"]
    assert rig.c.get(rig.url(library["id"]) + "/wiki").json()["items"] == []  # nothing partial is published


def test_citation_repair_attempts_are_bounded(rig, fake):
    library, (policy, _) = prepared(rig)
    broken = article_step("01-rules.md", article("Rules", cite(policy, 999)))
    good = article_step("01-rules.md", article("Rules", cite(policy, 4)))
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", broken, broken, good)
    report = generate(rig, library["id"])
    assert report["status"] == "complete" and report["unverified_before_repair"] >= 1
    prompts = fake.prompts("wiki-01-rules")
    assert len(prompts) == report["articles"][0]["attempts"] == 3
    assert all("Restate the explicit rules of these documents." in prompt for prompt in prompts)
    assert rig.c.get(rig.url(library["id"]) + "/wiki/01-rules.md").text.count("UNVERIFIED") == 0
