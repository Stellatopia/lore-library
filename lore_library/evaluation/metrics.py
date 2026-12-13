"""Pure local evaluation metrics for LL-F43.

All functions operate on in-memory observations and return explicit status ratios
(``measured``, ``lower_bound``, ``not_applicable``, ``unknown``). Missing or unverified
observations are never coerced to zero.
"""

from collections import Counter

VALID_OBSERVATION_STATES = {"complete", "partial", "unavailable"}
VALID_VERIFICATIONS = {"verified", "invalid", "unavailable"}


def _is_pos_int(value):
    return type(value) is int and value >= 1


def _ratio(status, numerator, denominator, value, counts=None):
    return {
        "status": status,
        "numerator": numerator,
        "denominator": denominator,
        "value": value,
        "counts": dict(counts) if counts is not None else {},
    }


def _index_bindings(bindings):
    indexed = {}
    for binding in bindings:
        if not isinstance(binding, dict):
            raise ValueError("binding must be a mapping")
        source_id = binding.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise ValueError("binding missing source_id")
        if binding.get("verification") not in VALID_VERIFICATIONS:
            raise ValueError(f"invalid binding verification disposition: {binding.get('verification')!r}")
        existing = indexed.get(source_id)
        if existing is not None and existing != binding:
            raise ValueError(f"conflicting binding identity for source_id {source_id}")
        indexed[source_id] = binding
    return indexed


def _classify_reference(ref, binding_map):
    if not isinstance(ref, dict):
        return "invalid"
    start = ref.get("start_line")
    end = ref.get("end_line")
    if not _is_pos_int(start) or not _is_pos_int(end) or start > end:
        return "invalid"
    binding = binding_map.get(ref.get("source_id"))
    if binding is None:
        return "invalid"
    if (
        ref.get("library_id") != binding.get("library_id")
        or ref.get("version") != binding.get("version")
        or ref.get("content_sha256") != binding.get("content_sha256")
        or not _is_pos_int(binding.get("line_count"))
        or end > binding["line_count"]
    ):
        return "invalid"
    verification = binding["verification"]
    if verification == "invalid":
        return "invalid"
    if verification == "unavailable":
        return "unverified"
    return "valid"


def reference_validity(references, bindings):
    """Fraction of canonical reference occurrences that are verified against intact bindings."""
    binding_map = _index_bindings(bindings)
    if references is None:
        return _ratio("unknown", None, None, None)
    counts = {"valid": 0, "invalid": 0, "unverified": 0}
    if not references:
        return _ratio("not_applicable", 0, 0, None, counts)
    for ref in references:
        counts[_classify_reference(ref, binding_map)] += 1
    total = len(references)
    status = "lower_bound" if counts["unverified"] > 0 else "measured"
    return _ratio(status, counts["valid"], total, counts["valid"] / total, counts)


def evidence_coverage(expected, observed, bindings):
    """Line-union coverage of expected source spans by verified observed references."""
    binding_map = _index_bindings(bindings)
    if expected is None:
        return _ratio("unknown", None, None, None)
    expected_lines = set()
    any_unverified = False
    for ref in expected:
        classification = _classify_reference(ref, binding_map)
        if classification == "invalid":
            raise ValueError("invalid expected reference")
        if classification == "unverified":
            any_unverified = True
        for line in range(ref["start_line"], ref["end_line"] + 1):
            expected_lines.add((ref["source_id"], line))
    denominator = len(expected_lines)
    if denominator == 0:
        return _ratio("not_applicable", 0, 0, None)
    if observed is None or any_unverified:
        return _ratio("unknown", None, denominator, None)
    observed_lines = set()
    for ref in observed:
        if _classify_reference(ref, binding_map) == "valid":
            for line in range(ref["start_line"], ref["end_line"] + 1):
                observed_lines.add((ref["source_id"], line))
    covered = len(expected_lines & observed_lines)
    return _ratio("measured", covered, denominator, covered / denominator)


def required_coverage(judgments):
    """Fraction of required claims judged supported; unassessed claims yield a lower bound."""
    if judgments is None:
        return _ratio("unknown", None, None, None)
    counts = Counter(judgments)
    total = len(judgments)
    if total == 0:
        return _ratio("not_applicable", 0, 0, None, counts)
    supported = counts.get("supported", 0)
    status = "lower_bound" if counts.get("not_assessed", 0) > 0 else "measured"
    return _ratio(status, supported, total, supported / total, counts)


def claim_support(judgments):
    """Fraction of assessed generated claims judged supported; not_assessed is tracked separately."""
    if judgments is None:
        return _ratio("unknown", None, None, None)
    counts = Counter(judgments)
    assessed = [label for label in judgments if label != "not_assessed"]
    denominator = len(assessed)
    if denominator == 0:
        return _ratio("not_applicable", 0, 0, None, counts)
    supported = sum(1 for label in assessed if label == "supported")
    return _ratio("measured", supported, denominator, supported / denominator, counts)


def ranked_retrieval(ranked, judgments, k, complete_population, observation_state):
    """Precision@k and Recall@k without duplicate credit or assuming unjudged items irrelevant."""
    if not _is_pos_int(k):
        raise ValueError("k must be a positive integer")
    if type(complete_population) is not bool:
        raise ValueError("complete_population must be a boolean")
    if not isinstance(judgments, dict) or not all(type(v) is bool for v in judgments.values()):
        raise ValueError("judgments must map unit identifiers to booleans")
    if observation_state not in VALID_OBSERVATION_STATES:
        raise ValueError(f"invalid observation_state: {observation_state}")
    if observation_state == "unavailable":
        if ranked is not None:
            raise ValueError("unavailable observation_state requires ranked=None")
    elif not isinstance(ranked, (list, tuple)):
        raise ValueError(f"observation_state {observation_state} requires a ranked sequence")

    total_relevant = sum(1 for relevant in judgments.values() if relevant is True)
    recall_denominator = total_relevant if complete_population else None

    if observation_state == "unavailable":
        return {
            "precision": _ratio("unknown", None, k, None),
            "recall": _ratio("unknown", None, recall_denominator, None),
        }

    top = []
    seen = set()
    duplicates = 0
    for item in ranked[:k]:
        if item in seen:
            duplicates += 1
        else:
            seen.add(item)
            top.append(item)

    relevant_hits = sum(1 for item in top if judgments.get(item) is True)
    irrelevant_hits = sum(1 for item in top if judgments.get(item) is False)
    unjudged = sum(1 for item in top if item not in judgments)
    counts = {
        "relevant": relevant_hits,
        "irrelevant": irrelevant_hits,
        "unjudged": unjudged,
        "duplicates": duplicates,
    }

    if observation_state == "partial":
        return {
            "precision": _ratio("unknown", None, k, None, counts),
            "recall": _ratio("unknown", None, recall_denominator, None, counts),
        }

    if unjudged > 0:
        precision = _ratio("unknown", None, k, None, counts)
    else:
        precision = _ratio("measured", relevant_hits, k, relevant_hits / k, counts)

    if not complete_population:
        recall = _ratio("unknown", None, None, None, counts)
    elif unjudged > 0:
        recall = _ratio("lower_bound", relevant_hits, total_relevant, relevant_hits / total_relevant, counts)
    elif total_relevant == 0:
        recall = _ratio("not_applicable", 0, 0, None, counts)
    else:
        recall = _ratio("measured", relevant_hits, total_relevant, relevant_hits / total_relevant, counts)
    return {"precision": precision, "recall": recall}
