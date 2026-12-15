"""Pure aggregation of knowledge-metric ratios (reserve item L02, LL-F43).

A *ratio* is the ``Ratio`` contract of the knowledge-evaluation schema: ``status``,
``numerator``, ``denominator``, ``value`` and ``counts``. Ratios are produced elsewhere
(retrieval precision and recall, citation support); nothing here measures retrieval or
judges a citation, so this module is not a second evaluator. It validates ratios against
the contract and aggregates many of them into one summary with explicit status
propagation: a value is never derived from an unknown or not-applicable input.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

STATUSES = frozenset({"measured", "lower_bound", "unknown", "not_applicable", "not_assessed"})
VALUED_STATUSES = frozenset({"measured", "lower_bound"})
RATIO_KEYS = frozenset({"status", "numerator", "denominator", "value", "counts"})


class MetricsError(ValueError):
    """A ratio or row does not satisfy the contract; the message never echoes input."""


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def validate_ratio(ratio: object) -> dict[str, Any]:
    """Return a validated copy of one ratio or raise :class:`MetricsError`.

    Structural rules come from the schema (exact keys, status enum, non-negative
    integers, value in ``[0, 1]``); semantic rules are that a valued ratio has
    ``numerator <= denominator`` with ``value == numerator / denominator``, an
    unknown ratio has no numerator, and a not-applicable ratio is ``0 / 0``.
    Booleans are never accepted as integers.
    """
    if not isinstance(ratio, Mapping) or set(ratio.keys()) != RATIO_KEYS:
        raise MetricsError("ratio must have exactly the five Ratio keys")
    status = ratio["status"]
    numerator, denominator, value, counts = (
        ratio["numerator"],
        ratio["denominator"],
        ratio["value"],
        ratio["counts"],
    )
    if status not in STATUSES:
        raise MetricsError("invalid ratio status")
    if not isinstance(counts, Mapping):
        raise MetricsError("counts must be an object")
    for count in counts.values():
        if not _is_count(count):
            raise MetricsError("counts must be non-negative integers")
    if numerator is not None and not _is_count(numerator):
        raise MetricsError("numerator must be a non-negative integer or null")
    if denominator is not None and not _is_count(denominator):
        raise MetricsError("denominator must be a non-negative integer or null")

    if status in VALUED_STATUSES:
        if numerator is None or denominator is None or denominator < 1 or numerator > denominator:
            raise MetricsError("a valued ratio needs 0 <= numerator <= denominator with denominator >= 1")
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise MetricsError("a valued ratio needs a finite value in [0, 1]")
        if not math.isclose(value, numerator / denominator, rel_tol=0.0, abs_tol=1e-12):
            raise MetricsError("value does not equal numerator / denominator")
        return _copy(ratio)

    if value is not None:
        raise MetricsError("a ratio without a value must have value null")
    if status == "not_applicable":
        if numerator != 0 or denominator != 0:
            raise MetricsError("a not-applicable ratio is 0 / 0")
    elif numerator is not None:
        raise MetricsError(f"an {status} ratio has no numerator")
    if status != "not_applicable" and denominator is not None and denominator < 1:
        raise MetricsError("a null-able denominator is either null or at least 1")
    return _copy(ratio)


def _copy(ratio: Mapping[str, Any]) -> dict[str, Any]:
    """A copy whose counts are copied too, so the caller owns the result."""
    validated = dict(ratio)
    validated["counts"] = dict(ratio["counts"])
    return validated


def _ratio(
    status: str, numerator: int | None, denominator: int | None, value: float | None, counts: dict[str, int]
) -> dict[str, Any]:
    return {
        "status": status,
        "numerator": numerator,
        "denominator": denominator,
        "value": value,
        "counts": counts,
    }


def aggregate(rows: Sequence[Mapping[str, object]], metric: str) -> dict[str, Any]:
    """Aggregate one metric across rows into pooled and averaged ratios.

    Each row maps metric names to ratios; a missing metric or ``None`` counts as
    unknown. Status propagation for both results: any unknown or not-assessed
    row makes the result unknown; otherwise any lower bound makes it a lower
    bound; otherwise it is measured. Not-applicable rows are left out of the
    denominators. The returned ``counts`` report how many rows fell in each
    status class.
    """
    if not isinstance(metric, str) or not metric:
        raise MetricsError("metric must be a non-empty string")
    tallies = {"cases": 0, "measured": 0, "lower_bound": 0, "unknown": 0, "not_applicable": 0}
    values: list[float] = []
    numerator_sum = 0
    denominator_sum = 0
    for row in rows:
        if not isinstance(row, Mapping):
            raise MetricsError("each row must map metric names to ratios")
        tallies["cases"] += 1
        raw = row.get(metric)
        if raw is None:
            tallies["unknown"] += 1
            continue
        ratio = validate_ratio(raw)
        status = ratio["status"]
        if status == "not_assessed":
            tallies["unknown"] += 1
            continue
        tallies[status] += 1
        if status in VALUED_STATUSES:
            values.append(float(ratio["value"]))
            numerator_sum += ratio["numerator"]
            denominator_sum += ratio["denominator"]

    if tallies["cases"] == 0 or tallies["unknown"] > 0:
        status = "unknown"
    elif tallies["lower_bound"] > 0:
        status = "lower_bound"
    elif tallies["measured"] > 0:
        status = "measured"
    else:
        status = "not_applicable"

    if status == "unknown":
        pooled = _ratio(status, None, denominator_sum if denominator_sum else None, None, tallies)
        averaged = _ratio(status, None, None, None, tallies)
    elif status == "not_applicable":
        pooled = _ratio(status, 0, 0, None, tallies)
        averaged = _ratio(status, 0, 0, None, tallies)
    else:
        pooled = _ratio(status, numerator_sum, denominator_sum, numerator_sum / denominator_sum, tallies)
        averaged = _ratio(status, None, len(values), math.fsum(values) / len(values), tallies)
    return {"metric": metric, "pooled": pooled, "averaged": averaged}


def summarize(rows: Sequence[Mapping[str, object]]) -> dict[str, dict[str, Any]]:
    """Aggregate every metric named anywhere in ``rows``, in sorted metric order."""
    metrics: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise MetricsError("each row must map metric names to ratios")
        for name in row.keys():
            if not isinstance(name, str) or not name:
                raise MetricsError("metric names must be non-empty strings")
            metrics.add(name)
    return {metric: aggregate(rows, metric) for metric in sorted(metrics)}
