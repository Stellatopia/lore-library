"""Explicit non-behavior seams and F40 replaceable runtime Protocol for LL-F38 / F39 / F40.

Every behavioral seam rejects with NotImplementedError: personal knowledge agent extensions
are an unapproved engineering preparation candidate awaiting Product Lead design reconciliation
and formal CP1/CP2 review.
"""

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class AgentRuntimeAdapter(Protocol):
    """F40 minimal replaceable runtime boundary over existing opencode.prepare/run/terminate seams."""

    def prepare(self, settings: Any) -> None: ...

    def run_turn(
        self,
        session: Any,
        context: dict[str, Any],
        *,
        purpose: str,
        run_id: str,
    ) -> dict[str, Any]: ...

    def close_session(self, session: Any) -> None: ...


def resolve_mode_tools(mode: str) -> frozenset[str]:
    """F38: return closed allowlist of service-owned tools for mode; fail closed on unknown mode."""
    raise NotImplementedError("personal knowledge agent is not implemented")


def classify_personal_query_outcome(
    *,
    mode: str,
    answer: str,
    source_refs: list[dict[str, Any]],
    wiki_refs: list[dict[str, Any]],
    run_ok: bool,
) -> dict[str, Any]:
    """F38: classify query outcome without ever promoting WikiRef to verified SourceRef."""
    raise NotImplementedError("personal knowledge agent is not implemented")


def validate_change_set(
    change_set: dict[str, Any],
    *,
    library_id: str,
    current_articles: dict[str, str],
    current_revision: int,
    authorized_scope: dict[str, Any],
) -> dict[str, str]:
    """Validate against server-held scope, never proposal authority; return unchanged peer bytes."""
    raise NotImplementedError("personal knowledge agent is not implemented")


def check_full_regeneration_guard(
    *, existing_articles: dict[str, str], replacement_scope: str | None
) -> None:
    """F38: refuse implicit full replacement when a non-empty maintained Wiki already exists."""
    raise NotImplementedError("personal knowledge agent is not implemented")


def build_operation_context(
    *,
    instruction: str,
    operation_kind: str,
    library_id: str,
    run_id: str,
    wiki_revision: int,
    active_sources: list[dict[str, Any]],
    mutation_scope: str,
) -> dict[str, Any]:
    """F39: assemble bounded context with untrusted-data framing and zero secret/oracle leakage."""
    raise NotImplementedError("personal knowledge agent is not implemented")


def execute_with_adapter(
    adapter: AgentRuntimeAdapter,
    *,
    settings: Any,
    session: Any,
    context: dict[str, Any],
    purpose: str,
    run_id: str,
) -> dict[str, Any]:
    """F40: execute one turn through the replaceable adapter seam and always close_session."""
    raise NotImplementedError("personal knowledge agent is not implemented")
