"""Reserve item L02: pure aggregation of knowledge-metric ratios.

Literal oracle: specs/fixtures/knowledge-metrics/summary-v1.json. Nothing here
measures retrieval or judges a citation; the module only validates and
aggregates ratios produced elsewhere, so it is not a second evaluator.
"""

import json
from pathlib import Path

import pytest

from lore_library.knowledge_metrics import MetricsError, aggregate, summarize, validate_ratio

FIXTURE = Path(__file__).resolve().parents[1] / "specs" / "fixtures" / "knowledge-metrics"
DOCUMENT = json.loads((FIXTURE / "summary-v1.json").read_text(encoding="utf-8"))


def measured(numerator, denominator, counts=None):
    return {
        "status": "measured",
        "numerator": numerator,
        "denominator": denominator,
        "value": numerator / denominator,
        "counts": dict(counts or {}),
    }


def test_summary_matches_the_literal_fixture():
    assert summarize(DOCUMENT["rows"]) == DOCUMENT["expected"]
    # Metrics are keyed in sorted order and every row contributes to the counts.
    assert list(summarize(DOCUMENT["rows"])) == ["citation_support", "precision", "recall"]
    assert aggregate(DOCUMENT["rows"], "precision")["pooled"]["counts"]["cases"] == 3


def test_unknown_dominates_and_lower_bound_survives():
    rows = [
        {"m": measured(1, 2)},
        {"m": {"status": "lower_bound", "numerator": 1, "denominator": 4, "value": 0.25, "counts": {}}},
    ]
    result = aggregate(rows, "m")
    assert result["pooled"] == {
        "status": "lower_bound",
        "numerator": 2,
        "denominator": 6,
        "value": 2 / 6,
        "counts": {"cases": 2, "measured": 1, "lower_bound": 1, "unknown": 0, "not_applicable": 0},
    }
    assert result["averaged"]["value"] == (0.5 + 0.25) / 2
    # One unknown row removes the value from both results but keeps the pooled denominator.
    unknown = {"status": "unknown", "numerator": None, "denominator": 10, "value": None, "counts": {}}
    result = aggregate([*rows, {"m": unknown}], "m")
    assert result["pooled"]["status"] == "unknown" and result["pooled"]["value"] is None
    assert result["pooled"]["denominator"] == 6
    assert result["averaged"] == {
        "status": "unknown",
        "numerator": None,
        "denominator": None,
        "value": None,
        "counts": {"cases": 3, "measured": 1, "lower_bound": 1, "unknown": 1, "not_applicable": 0},
    }


def test_missing_and_not_assessed_rows_are_unknown_and_not_applicable_is_excluded():
    not_applicable = {
        "status": "not_applicable",
        "numerator": 0,
        "denominator": 0,
        "value": None,
        "counts": {},
    }
    result = aggregate([{"m": measured(1, 4)}, {}, {"m": None}, {"m": not_applicable}], "m")
    # A missing metric and a null ratio are unknown rows; the result cannot claim a value.
    assert result["pooled"]["status"] == "unknown"
    assert result["pooled"]["counts"] == {
        "cases": 4,
        "measured": 1,
        "lower_bound": 0,
        "unknown": 2,
        "not_applicable": 1,
    }
    only_excluded = aggregate([{"m": not_applicable}, {"m": not_applicable}], "m")
    assert only_excluded["pooled"]["numerator"] == 0 and only_excluded["pooled"]["denominator"] == 0
    assert only_excluded["pooled"]["status"] == "not_applicable"
    not_assessed = {
        "status": "not_assessed",
        "numerator": None,
        "denominator": 4,
        "value": None,
        "counts": {"not_assessed": 1},
    }
    assert aggregate([{"m": not_assessed}], "m")["pooled"]["status"] == "unknown"


def test_no_rows_is_unknown_not_a_division_error():
    result = aggregate([], "m")
    assert result["pooled"]["status"] == "unknown" and result["pooled"]["value"] is None
    assert result["pooled"]["counts"] == {
        "cases": 0,
        "measured": 0,
        "lower_bound": 0,
        "unknown": 0,
        "not_applicable": 0,
    }
    assert summarize([]) == {}


@pytest.mark.parametrize("case", DOCUMENT["invalid"], ids=lambda case: case["name"])
def test_invalid_ratios_are_refused(case):
    with pytest.raises(MetricsError):
        validate_ratio(case["ratio"])
    with pytest.raises(MetricsError):
        aggregate([{"m": case["ratio"]}], "m")


def test_validation_returns_a_copy_and_rejects_bad_calls():
    ratio = measured(1, 2, {"relevant": 1})
    validated = validate_ratio(ratio)
    assert validated == ratio and validated is not ratio and validated["counts"] is not ratio["counts"]
    validated["counts"]["relevant"] = 99
    assert ratio["counts"] == {"relevant": 1}
    for bad in (None, "", 3, ("m",)):
        with pytest.raises(MetricsError):
            aggregate([], bad)
    with pytest.raises(MetricsError):
        aggregate(["not-a-row"], "m")
    with pytest.raises(MetricsError):
        summarize(["not-a-row"])
    with pytest.raises(MetricsError):
        summarize([{3: measured(1, 2)}])


def test_messages_never_echo_input():
    sentinel = "sentinel-not-a-secret"
    bad = {"status": sentinel, "numerator": None, "denominator": None, "value": None, "counts": {}}
    with pytest.raises(MetricsError) as raised:
        validate_ratio(bad)
    assert sentinel not in str(raised.value)
