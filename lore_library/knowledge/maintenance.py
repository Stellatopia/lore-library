"""Explicit non-behavior seams for LL-F25 deterministic reference/currentness and optional maintenance.

Every seam rejects with NotImplementedError: LL-F25 is an optional, unapproved engineering
preparation candidate awaiting Product Lead design reconciliation and formal CP1/CP2 review.
No background scheduler, no model calls, no external dependencies.
"""

from typing import Any


def collect_deterministic_signals(
    *,
    library_id: str,
    knowledge_revision: int,
    corpus_revision: int,
    articles: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    index_current: bool,
    as_of: str | None = None,
) -> dict[str, Any]:
    """F25: compute bounded HealthCheckReport purely from committed local state (0 model calls)."""
    raise NotImplementedError("proactive maintenance is not implemented")


def classify_query_failure_signal(problem_type: str) -> str:
    """F25: distinguish operational retrieval/runtime failure from knowledge absence (never a gap)."""
    raise NotImplementedError("proactive maintenance is not implemented")


def plan_maintenance_apply(
    *,
    mode: str,
    library_id: str,
    expected_knowledge_revision: int,
    current_articles: dict[str, str],
    current_revision: int,
    authorized_scope: dict[str, Any] | None,
    change_set: dict[str, Any] | None,
) -> dict[str, Any]:
    """F25: evaluate inspect_only vs owner-authorized scoped apply with no-op idempotence."""
    raise NotImplementedError("proactive maintenance is not implemented")
