"""Offline deterministic replay (PR #49 scope, approved by review 6334759625).

Replay re-derives every metric result from the immutable artifacts a report references, so a second
replay reproduces the first measurement exactly. It never mutates an input, never reads outside the
bundle directory, and never scores against a Wiki snapshot that is not the oracle's own.
"""

import hashlib
import json
import os
import secrets
import uuid
from pathlib import Path

from lore_library.evaluation.metrics import ranked_retrieval

SUPPORTED_SCORERS = frozenset({("evidence_coverage", "1"), ("reference_validity", "1")})


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _inside(bundle_root, locator):
    """True when ``locator`` resolves to a path strictly below ``bundle_root``."""
    return bundle_root.resolve() in locator.resolve().parents


def _resolve(bundle, reference):
    """Resolve a bundle-relative ``ArtifactRef`` into ``(document, raw_bytes)`` or raise.

    An absolute or parent-escaping locator is refused before any read. A digest mismatch or an
    ``artifact_id`` that differs from the loaded object's own id is refused before any output.
    """
    if not isinstance(reference, dict):
        raise ValueError("artifact reference must be an object")
    relative = reference.get("path")
    if not isinstance(relative, str) or not relative:
        raise ValueError("artifact locator must be a non-empty relative path")
    locator = Path(relative)
    if locator.is_absolute() or ".." in locator.parts:
        raise ValueError("artifact locator must stay inside the bundle")
    target = Path(bundle) / locator
    if not _inside(Path(bundle), target):
        raise ValueError("artifact locator must stay inside the bundle")
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise OSError(f"referenced artifact is unreadable: {relative}") from exc
    if _sha256(raw) != reference.get("sha256"):
        raise ValueError(f"artifact digest mismatch: {relative}")
    document = json.loads(raw)
    if not isinstance(document, dict) or document.get("artifact_id") != reference.get("artifact_id"):
        raise ValueError("artifact id does not match its reference")
    return document, raw


def _load_optional(bundle, reference):
    return None if reference is None else _resolve(bundle, reference)[0]


def _expected_units(oracle, observation):
    """The oracle's expected ``(document_key, line)`` units for this observation's case."""
    units = set()
    for case in oracle.get("cases", []):
        if case.get("case_id") != observation.get("case_id"):
            continue
        for span in case.get("expected_lines", []):
            for line in range(span["start_line"], span["end_line"] + 1):
                units.add((span["document_key"], line))
    return units


def _observed_units(observation, collection):
    """The ``(document_key, line)`` units a ``{state, items}`` reference collection actually covers.

    A source maps to a document key only through a verified source binding; a reference whose source
    has no binding is never credited.
    """
    if collection["state"] == "unavailable":
        return None
    bindings = observation["source_bindings"]
    key_by_source = {}
    if bindings["state"] == "complete":
        key_by_source = {b["source_id"]: b["document_key"] for b in bindings["items"]}
    covered = set()
    for reference in collection["items"] or []:
        key = key_by_source.get(reference.get("source_id"))
        if key is None:
            continue
        for line in range(reference["start_line"], reference["end_line"] + 1):
            covered.add((key, line))
    return covered


def _measured(numerator, denominator):
    return {
        "status": "measured",
        "numerator": numerator,
        "denominator": denominator,
        "value": (numerator / denominator) if denominator else 0,
        "counts": {},
    }


def _unknown(denominator):
    return {
        "status": "unknown",
        "numerator": None,
        "denominator": denominator,
        "value": None,
        "counts": {},
    }


def _ratio_for(metric, observation, oracle):
    """Re-derive one metric ratio from the observation's own collections (REP-01)."""
    if (metric["metric_id"], metric["evaluator_revision"]) not in SUPPORTED_SCORERS:
        raise ValueError("unsupported scorer revision")
    population = _expected_units(oracle, observation)
    if metric["object"] == "answer":
        collection = observation["answer"]["final_references"]
    elif metric["object"] == "retrieval":
        collection = observation["reads"] if metric["scope"].endswith(":reads") else observation["retrievals"]
    else:
        collection = {"state": "unavailable", "items": None}
    covered = _observed_units(observation, collection)
    if covered is None:
        return _unknown(len(population))
    return _measured(len(covered & population), len(population))


def _publish_exclusive(target, payload):
    """Write one new artifact; never overwrite, and remove the temp file on any failure."""
    if target.exists() or target.is_symlink():
        raise FileExistsError("replay output already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.{secrets.token_hex(8)}.part"
    owned = False
    try:
        with open(tmp, "xb") as handle:
            owned = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, target)
    finally:
        if owned:
            tmp.unlink(missing_ok=True)


def replay_report(bundle, report_rel, out_path):
    """Re-derive a report's results from its immutable inputs and write a linked new report.

    The new report gets a fresh ``artifact_id`` and records the source report in ``replay_of``.
    Nothing under ``bundle`` is modified; the only new file is ``out_path``.
    """
    bundle_root = Path(bundle)
    report_path = bundle_root / report_rel
    if not _inside(bundle_root, report_path):
        raise ValueError("report locator must stay inside the bundle")
    try:
        report_raw = report_path.read_bytes()
    except OSError as exc:
        raise OSError("report is missing") from exc
    report = json.loads(report_raw)
    if not isinstance(report, dict) or report.get("artifact_type") != "evaluation_report":
        raise ValueError("not an evaluation report")

    oracle = _load_optional(bundle, report.get("oracle"))
    profile = _resolve(bundle, report["profile"])[0]
    # Refuse an unsupported scorer before any result is derived or any output is written.
    for metric in profile["metrics"]:
        if (metric["metric_id"], metric["evaluator_revision"]) not in SUPPORTED_SCORERS:
            raise ValueError("unsupported scorer revision")
    _load_optional(bundle, report.get("dataset"))
    _load_optional(bundle, report.get("manifest"))
    observations = [_resolve(bundle, ref)[0] for ref in report["observations"]]
    # Judgments are digest/id-verified as referenced artifacts; replay does not re-score them.
    for reference in report["judgments"]:
        _resolve(bundle, reference)

    results = []
    for previous in report["results"]:
        metric = previous["profile_metric"]
        observation = next(
            o for o in observations if o["artifact_id"] == previous["observations"][0]["artifact_id"]
        )
        results.append(
            {
                "profile_metric": metric,
                "population": previous["population"],
                "unit": previous["unit"],
                "ratio": _ratio_for(metric, observation, oracle),
                "judgment": None,
                "limitations": [],
                "observations": previous["observations"],
                "measurement": None,
            }
        )

    new_report = dict(report)
    new_report["artifact_id"] = str(uuid.uuid4())
    new_report["replay_of"] = {
        "artifact_id": report["artifact_id"],
        "path": report_rel,
        "sha256": _sha256(report_raw),
    }
    new_report["results"] = results
    _publish_exclusive(Path(out_path), json.dumps(new_report, indent=2, ensure_ascii=False).encode("utf-8"))
    return new_report


def score_ranked_snapshot(
    observed_snapshot_sha256,
    oracle_snapshot_sha256,
    ranked,
    judgments,
    k,
    complete_population,
    observation_state,
):
    """RUN-04: score ranked relevance only when the observed snapshot is the oracle's own.

    An unknown or different observed snapshot is withheld as ``unknown`` for both measures, never
    scored. Duplicate ranks keep their order and each unit is credited at most once.
    """
    if observed_snapshot_sha256 is None or observed_snapshot_sha256 != oracle_snapshot_sha256:
        recall_denominator = sum(1 for value in judgments.values() if value is True)
        recall_denominator = recall_denominator if complete_population else None
        return {
            "precision": _unknown(k),
            "recall": _unknown(recall_denominator),
        }
    # The oracle's own snapshot: score with the approved pure primitive (precision denominator k,
    # duplicate ranks credited at most once, unjudged items never assumed irrelevant).
    return ranked_retrieval(ranked, judgments, k, complete_population, observation_state)
