"""Served knowledge responses conform to the proposed contract (CP2 T01 route/schema oracle).

Behavior is asserted by the other modules; here every documented response shape is produced once
against the real service and validated against the contract component it claims.
"""

import json
import re

import pytest
from pipeline import (
    KIND,
    POLICY,
    answer_step,
    article,
    article_step,
    cite,
    generate,
    plan_step,
    prepared,
    read_step,
    ref,
    search,
    search_step,
    topic,
    validate,
)

from conftest import ROOT, assert_problem

pytestmark = pytest.mark.usefixtures("fresh")


def indexed(rig, fake):
    """A library with one indexed article, then a clean script queue."""
    library, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    generate(rig, library["id"])
    fake.clear()
    return library, policy


def test_generation_report_conforms_for_complete_and_incomplete_outcomes(rig, fake):
    library, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    validate(generate(rig, library["id"]), "GenerationReport")
    fake.clear()
    fake.script("wiki-plan", plan_step(topic("limits", [policy])))  # the article is never saved
    validate(generate(rig, library["id"]), "GenerationReport")


def test_resolution_conforms_for_resolved_and_failed_results(rig):
    library, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    url = rig.url(library["id"]) + "/sources/resolve"

    def post(source_ref):
        response = rig.c.post(url, json={"source_ref": source_ref})
        assert response.status_code == 200, response.text
        validate(response.json(), "Resolution")
        return response.json()

    assert post(ref(policy, 3, 4))["status"] == "resolved"
    assert post(ref(policy, 9))["status"] == "failed"
    assert post(ref(policy, 4, content_sha256="0" * 64))["status"] == "failed"
    missing = post(ref({"id": "00000000-0000-0000-0000-000000000000"}, 1))
    assert missing["status"] == "failed" and missing["error"] == "source_not_found"


def test_search_response_and_its_references_conform(rig, fake):
    library, _ = indexed(rig, fake)
    response = search(rig, library["id"], "limit")
    assert response.status_code == 200, response.text
    validate(response.json(), "SearchResponse")
    assert response.json()["hits"]
    for hit in response.json()["hits"]:
        for reference in hit["source_refs"]:
            validate(reference, "SourceRef")


@pytest.mark.parametrize(
    "build,status",
    [
        (
            lambda s: [*search_step("limit"), *read_step(ref(s, 4)), *answer_step("Limit.", ref(s, 4))],
            "grounded",
        ),
        (lambda s: [*search_step("limit"), {"text": "Unknown.\n\nREFS: []"}], "insufficient_evidence"),
        (lambda s: [{"crash": 3}], "failed"),
    ],
)
def test_answer_conforms_for_grounded_insufficient_and_failed(rig, fake, build, status):
    library, policy = indexed(rig, fake)
    fake.script("ask", build(policy))
    response = rig.c.post(rig.url(library["id"]) + "/ask", json={"question": "What is the limit?"})
    assert response.status_code == 200, response.text
    validate(response.json(), "Answer")
    assert response.json()["grounding_status"] == status


def test_problem_responses_carry_the_declared_stable_type(rig):
    library, _ = prepared(rig, sources=(("POL-001.md", POLICY),))
    url = rig.url(library["id"])
    for response, kind in (
        (rig.c.post(url + "/search", json={"query": "limit"}), "index-missing"),
        (rig.c.post(url + "/ask", json={"question": "limit?"}), "index-missing"),
        (rig.c.get(url + "/wiki/01-missing.md"), "wiki-not-found"),
        (rig.c.get(url + "/wiki/notes.md"), "invalid-input"),
        (rig.c.post(url + "/search", json={"query": ""}), "invalid-input"),
        (rig.c.get(url + "/wiki"), None),
    ):
        if kind is None:
            assert response.status_code == 200, response.text
            continue
        problem = assert_problem(response, response.status_code, KIND + kind)
        assert problem["type"] == KIND + kind, problem
        assert str(rig.root) not in response.text and "traceback" not in response.text.lower()


def test_every_problem_type_declared_by_the_contracts_is_a_stable_public_problem():
    """Each documented problem type exists with the documented status in the product's problem set."""
    from lore_library.problems import PROBLEMS

    contracts = sorted((ROOT / "specs/contracts").glob("*.openapi.json"))
    assert [path.name for path in contracts] == [
        "knowledge-pipeline.openapi.json",
        "library-management.openapi.json",
        "raw-source-ingestion.openapi.json",
    ]
    declared = set()
    for path in contracts:
        document = json.loads(path.read_text(encoding="utf-8"))
        examples_ = json.dumps(document).count("urn:lorelibrary:problem:")
        assert examples_ > 0, path.name
        for match in re.finditer(
            r'"type":\s*"(urn:lorelibrary:problem:([a-z-]+))",\s*"title":\s*"[^"]*",\s*"status":\s*(\d+)',
            json.dumps(document),
        ):
            declared.add((match.group(2), int(match.group(3))))

    assert declared
    for kind, status in declared:
        assert PROBLEMS.get(kind, (None,))[0] == status, kind
