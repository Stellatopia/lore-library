"""Explicit non-behavior seams for the PR #49 offline replay scope (REP-01/02, RUN-04)."""

SUPPORTED_SCORERS = frozenset({("evidence_coverage", "1"), ("reference_validity", "1")})


def replay_report(bundle, report_rel, out_path):
    """REP-01/02: not implemented; offline deterministic replay is an unapproved increment."""
    raise NotImplementedError("offline replay is not implemented")


def score_ranked_snapshot(
    observed_snapshot_sha256,
    oracle_snapshot_sha256,
    ranked,
    judgments,
    k,
    complete_population,
    observation_state,
):
    """RUN-04: not implemented."""
    raise NotImplementedError("offline replay is not implemented")
