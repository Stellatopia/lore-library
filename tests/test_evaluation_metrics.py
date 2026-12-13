"""Candidate CP2: independent literal metric oracles for LL-F43.

These tests exercise public local functions, not a test-side evaluator. No database,
model, private dataset or expected-output generator is needed.
"""

from importlib import import_module

import pytest

LIBRARY = "10000000-0000-4000-8000-000000000001"
FOREIGN = "10000000-0000-4000-8000-000000000002"
SOURCE = "20000000-0000-4000-8000-000000000001"
OTHER = "20000000-0000-4000-8000-000000000002"
UNREAD = "20000000-0000-4000-8000-000000000003"
DIGEST = "a" * 64


def metric(name, *args):
    return getattr(import_module("lore_library.evaluation.metrics"), name)(*args)


def binding(source, *, verification="verified"):
    return {
        "library_id": LIBRARY,
        "source_id": source,
        "version": 1,
        "filename": "policy.md",
        "content_sha256": DIGEST,
        "line_count": 8,
        "verification": verification,
    }


def reference(start, end, **changes):
    value = {
        "library_id": LIBRARY,
        "source_id": SOURCE,
        "version": 1,
        "filename": "policy.md",
        "content_sha256": DIGEST,
        "start_line": start,
        "end_line": end,
    }
    return value | changes


def check_ratio(result, status, numerator, denominator, value):
    assert result["status"] == status
    assert result["numerator"] == numerator
    assert result["denominator"] == denominator
    if value is None:
        assert result["value"] is None
    else:
        assert result["value"] == pytest.approx(value)


def test_reference_occurrences_count_unknown_separately_from_invalid():
    bindings = [binding(SOURCE), binding(UNREAD, verification="unavailable")]
    valid = reference(2, 3)
    refs = [valid, valid, reference(2, 3, version=2), reference(2, 3, source_id=UNREAD)]
    result = metric("reference_validity", refs, bindings)
    check_ratio(result, "lower_bound", 2, 4, 0.5)
    assert result["counts"] == {"valid": 2, "invalid": 1, "unverified": 1}


@pytest.mark.parametrize(
    "changes",
    [
        {"library_id": FOREIGN},
        {"content_sha256": "b" * 64},
        {"version": 2},
        {"start_line": True},
        {"start_line": 0},
        {"start_line": 5},
        {"end_line": 9},
    ],
)
def test_bad_canonical_references_are_invalid_even_with_same_filename(changes):
    result = metric("reference_validity", [reference(2, 4, **changes)], [binding(SOURCE)])
    check_ratio(result, "measured", 0, 1, 0)
    assert result["counts"] == {"valid": 0, "invalid": 1, "unverified": 0}


def test_line_union_counts_overlap_once_and_never_credits_other_source():
    expected = [reference(2, 5)]
    observed = [
        reference(2, 3),
        reference(3, 4),
        reference(3, 4),
        reference(5, 5, source_id=OTHER),
    ]
    result = metric("evidence_coverage", expected, observed, [binding(SOURCE), binding(OTHER)])
    check_ratio(result, "measured", 3, 4, 0.75)


@pytest.mark.parametrize(
    ("expected", "observed", "status", "numerator", "denominator", "value"),
    [
        ([reference(2, 5)], [], "measured", 0, 4, 0),
        ([reference(2, 5)], None, "unknown", None, 4, None),
        ([], [], "not_applicable", 0, 0, None),
        (None, [], "unknown", None, None, None),
    ],
)
def test_missing_and_empty_observations_have_distinct_meanings(
    expected, observed, status, numerator, denominator, value
):
    result = metric("evidence_coverage", expected, observed, [binding(SOURCE)])
    check_ratio(result, status, numerator, denominator, value)


def test_reference_empty_and_missing_are_not_grounding_success():
    check_ratio(
        metric("reference_validity", [], [binding(SOURCE)]),
        "not_applicable",
        0,
        0,
        None,
    )
    check_ratio(
        metric("reference_validity", None, [binding(SOURCE)]),
        "unknown",
        None,
        None,
        None,
    )


def test_required_claim_coverage_is_not_generated_claim_support():
    required = metric("required_coverage", ["supported"] * 6)
    generated = metric("claim_support", ["supported"] * 6 + ["contradicted"] * 18)
    check_ratio(required, "measured", 6, 6, 1)
    check_ratio(generated, "measured", 6, 24, 0.25)


def test_partial_judgments_do_not_disappear():
    required = metric("required_coverage", ["supported", "insufficient", "not_assessed", "missing"])
    check_ratio(required, "lower_bound", 1, 4, 0.25)
    generated = metric("claim_support", ["supported", "contradicted", "insufficient", "not_assessed"])
    check_ratio(generated, "measured", 1, 3, 1 / 3)
    assert generated["counts"]["not_assessed"] == 1


def test_ranking_does_not_repeat_credit_or_assume_unjudged_irrelevant():
    judgments = {"a": True, "b": False, "c": True}
    result = metric("ranked_retrieval", ["a", "a", "b"], judgments, 3, True, "complete")
    check_ratio(result["precision"], "measured", 1, 3, 1 / 3)
    check_ratio(result["recall"], "measured", 1, 2, 0.5)
    result = metric("ranked_retrieval", ["a", "unknown"], judgments, 3, False, "complete")
    assert result["precision"]["status"] == "unknown"
    assert result["recall"]["status"] == "unknown"
    assert result["precision"]["counts"]["unjudged"] == 1


def test_known_short_ranking_is_distinct_from_partial_or_unavailable():
    judgments = {"a": True, "b": False, "c": True}
    complete = metric("ranked_retrieval", ["a", "b"], judgments, 3, True, "complete")
    check_ratio(complete["precision"], "measured", 1, 3, 1 / 3)
    check_ratio(complete["recall"], "measured", 1, 2, 0.5)
    empty = metric("ranked_retrieval", [], judgments, 3, True, "complete")
    check_ratio(empty["precision"], "measured", 0, 3, 0)
    check_ratio(empty["recall"], "measured", 0, 2, 0)
    for ranked, state in ((["a", "b"], "partial"), (None, "unavailable")):
        result = metric("ranked_retrieval", ranked, judgments, 3, True, state)
        assert result["precision"]["status"] == "unknown"
        assert result["precision"]["numerator"] is None
        assert result["precision"]["denominator"] == 3
        assert result["precision"]["value"] is None
        assert result["recall"]["status"] == "unknown"
        assert result["recall"]["numerator"] is None
        assert result["recall"]["denominator"] == 2
        assert result["recall"]["value"] is None


@pytest.mark.parametrize(("ranked", "state"), [(None, "complete"), ([], "unavailable"), ([], "invalid")])
def test_inconsistent_ranked_observation_rejected(ranked, state):
    with pytest.raises(ValueError):
        metric("ranked_retrieval", ranked, {"a": True}, 3, True, state)


def test_unverified_expected_binding_cannot_earn_exact_coverage():
    result = metric(
        "evidence_coverage",
        [reference(2, 5)],
        [reference(2, 5)],
        [binding(SOURCE, verification="unavailable")],
    )
    assert result["status"] == "unknown"
    assert result["numerator"] is None
    assert result["denominator"] == 4
    assert result["value"] is None


@pytest.mark.parametrize(
    "conflict",
    [
        {"content_sha256": "b" * 64},
        {"verification": "unavailable"},
        {"line_count": 9},
    ],
)
def test_conflicting_binding_identity_rejected(conflict):
    bindings = [binding(SOURCE), binding(SOURCE) | conflict]
    with pytest.raises(ValueError):
        metric("evidence_coverage", [reference(2, 5)], [reference(2, 3)], bindings)
    with pytest.raises(ValueError):
        metric("reference_validity", [reference(2, 3)], bindings)


@pytest.mark.parametrize("bad_expected", [reference(5, 2), reference(2, 9), reference(2, 3, source_id=OTHER)])
def test_invalid_expected_ranges_raise_value_error(bad_expected):
    with pytest.raises(ValueError):
        metric("evidence_coverage", [bad_expected], [reference(2, 3)], [binding(SOURCE)])


def test_precision_is_known_when_occupied_slots_are_judged_without_full_recall():
    """EVAL-R01: precision and recall are independent under an incomplete relevant population."""
    result = metric("ranked_retrieval", ["a"], {"a": True}, 1, False, "complete")
    check_ratio(result["precision"], "measured", 1, 1, 1)
    check_ratio(result["recall"], "unknown", None, None, None)
    result = metric("ranked_retrieval", ["b", "c"], {"b": False, "c": True}, 3, False, "complete")
    check_ratio(result["precision"], "measured", 1, 3, 1 / 3)
    assert result["recall"]["status"] == "unknown" and result["recall"]["value"] is None


def test_unjudged_slot_withholds_exact_precision_and_bounds_recall():
    """EVAL-R01: an unjudged occupied slot never earns exact precision or assumes irrelevance."""
    result = metric("ranked_retrieval", ["a", "zzz"], {"a": True, "b": True}, 2, True, "complete")
    check_ratio(result["precision"], "unknown", None, 2, None)
    check_ratio(result["recall"], "lower_bound", 1, 2, 0.5)
    assert result["precision"]["counts"] == {"relevant": 1, "irrelevant": 0, "unjudged": 1, "duplicates": 0}
    assert result["recall"]["counts"] == result["precision"]["counts"]


def test_known_invalid_verification_is_invalid_not_unverified():
    """EVAL-R01: a binding whose original was checked and found invalid makes references invalid."""
    result = metric("reference_validity", [reference(2, 3)], [binding(SOURCE, verification="invalid")])
    check_ratio(result, "measured", 0, 1, 0)
    assert result["counts"] == {"valid": 0, "invalid": 1, "unverified": 0}


@pytest.mark.parametrize("verification", ["Verified", "pending", None, True])
def test_unknown_verification_disposition_is_an_input_error(verification):
    with pytest.raises(ValueError):
        metric("reference_validity", [reference(2, 3)], [binding(SOURCE, verification=verification)])


@pytest.mark.parametrize(
    "changes",
    [
        {"judgments": {"a": "yes"}},
        {"judgments": None},
        {"complete_population": "yes"},
        {"ranked": "abc"},
        {"ranked": None},
    ],
)
def test_contradictory_ranked_inputs_are_rejected(changes):
    """EVAL-R01: reject contradictory state/shape instead of producing a ratio."""
    options = {"judgments": {"a": True}, "complete_population": True, "ranked": ["a"]} | changes
    with pytest.raises(ValueError):
        metric(
            "ranked_retrieval",
            options["ranked"],
            options["judgments"],
            1,
            options["complete_population"],
            "complete",
        )


def test_zero_relevant_population_with_unjudged_hit_does_not_divide_by_zero():
    """EVAL-R01a: a zero recall denominator remains inapplicable even with unjudged hits."""
    result = metric("ranked_retrieval", ["x"], {"a": False}, 1, True, "complete")
    check_ratio(result["precision"], "unknown", None, 1, None)
    check_ratio(result["recall"], "not_applicable", 0, 0, None)
    assert result["recall"]["counts"] == {"relevant": 0, "irrelevant": 0, "unjudged": 1, "duplicates": 0}
