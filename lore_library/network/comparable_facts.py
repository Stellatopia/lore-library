"""Read-only comparisons of fixed, verified #527 edges in one current network snapshot.

The caller supplies the original relation value, unit and qualifiers with the edge properties.
The source is the verified subject key, never a display name. Recompute on snapshot changes.
"""

import json
import re
from collections import defaultdict
from fractions import Fraction
from itertools import combinations

_UNITS = {
    "元": ("CNY", 1),
    "万元": ("CNY", 10000),
    "亿元": ("CNY", 100000000),
    "克": ("mass", 1),
    "千克": ("mass", 1000),
    "kg": ("mass", 1000),
    "g": ("mass", 1),
}


def _year(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{3}", value) is not None


def _amount(row):
    value = row.get("value")
    unit = _UNITS.get(row.get("unit"))
    if unit and isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value):
        dimension, scale = unit
        return dimension, Fraction(value) * scale
    return None, None


def _pair(a, b):
    return frozenset(json.dumps(hit, sort_keys=True) for hit in (a, b))


def _compare(left, right, decisions):
    a, b = left["properties"], right["properties"]
    x, y = a.get("qualifiers", {}), b.get("qualifiers", {})
    if a["subject"]["type"] != b["subject"]["type"] or a["object"]["type"] != b["object"]["type"]:
        return "pending", "different endpoint types"
    if x.get("scope") != y.get("scope") or a.get("note") != b.get("note"):
        return "pending", "different scope or definition"
    if (x.keys() | y.keys()) - {"period", "scope", "unique"}:
        return "pending", "unsupported qualifiers"

    verb = a["verb"]
    if verb == "founded-in":
        years = [row.get("value") or row["object"]["name"] for row in (a, b)]
        if any(
            _year(row["object"]["name"]) and row["object"]["name"] != year
            for row, year in zip((a, b), years, strict=True)
        ):
            return "pending", "inconsistent founding year fields"
        if not all(_year(year) for year in years) or any(
            row.get("unit") not in (None, "年") for row in (a, b)
        ):
            return "pending", "unverified founding year"
        if x != y:
            return "pending", "different founding criteria"
        return (
            ("consistent", "same founding year")
            if years[0] == years[1]
            else ("potential-conflict", "different founding years")
        )

    if not x.get("scope") or not x["scope"].strip():
        return "pending", "missing scope"
    if not _year(x.get("period")) or not _year(y.get("period")):
        return "pending", "missing or unsupported period"
    if verb in ("belongs-to", "partner-of"):
        if any(row.get("value") or row.get("unit") for row in (a, b)):
            return "pending", "unsupported relationship value"
        if x["period"] != y["period"]:
            return "explainable", "different periods"
        if left["target"] == right["target"]:
            return "consistent", "same verified target"
        if verb == "partner-of":
            return "explainable", "partners can coexist"
        pair = _pair(a["object"]["mention"], b["object"]["mention"])
        if decisions.get(pair) != {"different"}:
            return "pending", "unresolved affiliation target"
        if x.get("unique") == y.get("unique") == "true":
            return "potential-conflict", "exclusive affiliation in the same period"
        return "pending", "exclusivity not established"

    if not a.get("value") and not b.get("value"):
        return "pending", "unsupported relationship"
    if left["target"] != right["target"]:
        return "pending", "different measures"
    dimension, amount = _amount(a)
    other_dimension, other_amount = _amount(b)
    if not dimension or dimension != other_dimension:
        return "pending", "invalid value or incompatible units"
    if x["period"] != y["period"]:
        return "explainable", "different periods"
    if amount == other_amount:
        return "consistent", "equal after unit conversion"
    if x.get("unique") == y.get("unique") == "true":
        return "potential-conflict", "different values for a single measure"
    return "pending", "single-valued measure not established"


def compare_facts(network_id, edges, *, target_decisions=()):
    """Compare current located edges, retaining both records.

    Supply effective (left mention, right mention, decision) triples from the same
    verified snapshot. Only explicit, unopposed "different" supports exclusive
    affiliation conflicts. Confirmed sameness must already be reflected in the projection.
    """
    decisions = defaultdict(set)
    for a, b, decision in target_decisions:
        decisions[_pair(a, b)].add(decision)
    groups = defaultdict(dict)
    for edge in edges:
        row = edge["properties"]
        if not edge["source"] or not edge["target"] or not row["evidence"]:
            continue
        if any(ref["network_id"] != network_id or not ref.get("quote") for ref in row["evidence"]):
            continue
        if any(
            row[role]["status"] != "located"
            or not row[role]["mention"]
            or row[role]["mention"]["network_id"] != network_id
            for role in ("subject", "object")
        ):
            continue
        groups[edge["source"], row["verb"]][json.dumps(edge, sort_keys=True)] = edge
    results = []
    for key in sorted(groups):
        ordered = [groups[key][record] for record in sorted(groups[key])]
        for left, right in combinations(ordered, 2):
            status, reason = _compare(left, right, decisions)
            results.append({"left": left, "right": right, "status": status, "reason": reason})
    return results
