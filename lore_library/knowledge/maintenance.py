"""LL-F25 deterministic maintenance: a bounded health report computed from committed local state,
and the plan of one owner-directed Wiki change set. Zero model calls, no scheduler, no background
work and no external dependency: every function here is pure and inspects only what it is given.
The JSON shapes are the ones of specs/contracts/proactive-maintenance.schema.json.
"""

import re
from datetime import date

from lore_library.knowledge import wiki
from lore_library.knowledge.agent_contract import is_int, validate_change_set
from lore_library.problems import PROBLEMS

PROBLEM_PREFIX = "urn:lorelibrary:problem:"
# A retrieval or runtime that is unavailable says nothing about the knowledge: it is never a gap.
OPERATIONAL = frozenset(
    {
        "runtime-unavailable",
        "index-missing",
        "persistence-unavailable",
        "runtime-busy",
        "commit-outcome-unknown",
        "internal-error",
        "source-integrity-failure",
    }
)
PROPOSED = {
    "stale_reference_superseded": "review_and_update_article",
    "broken_reference_removed": "clean_or_retain_derived_note",
    "broken_reference_invalid_range": "review_and_update_article",
    "unreferenced_current_source": "consider_incorporating_source",
    "declared_expiry_reached": "review_declared_expiry",
    "index_noncurrent": "rebuild_qmd_index",
}
LOCATOR_ONLY = "A mechanical locator check only; no source or line number is guessed, nothing is rewritten."
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _day(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        raise ValueError("a date is YYYY-MM-DD")
    return date.fromisoformat(value)  # an impossible month or day is refused here


def collect_deterministic_signals(
    *,
    library_id: str,
    knowledge_revision: int,
    corpus_revision: int,
    articles: list[dict],
    sources: list[dict],
    index_current: bool,
    as_of: str | None = None,
) -> dict:
    """F25: compute bounded HealthCheckReport purely from committed local state (0 model calls).

    ``articles`` are the committed Wiki articles ({filename, content}); ``sources`` are the library's
    editions ({source_id, status, successor_source_id, line_count, effective_until}). Every signal
    names an exact locator and states its own limitation: a stale or broken citation locator is not a
    verdict on the owner's prose, an uncited source is not a proven gap, a declared expiry is not
    falsity, and an article without citations emits nothing.
    """
    if not isinstance(library_id, str) or not UUID.fullmatch(library_id):
        raise ValueError("the library is named by UUID")
    if not is_int(knowledge_revision) or knowledge_revision < 0:
        raise ValueError("the knowledge revision is a non-negative integer")
    if not is_int(corpus_revision) or corpus_revision < 0:
        raise ValueError("the corpus revision is a non-negative integer")
    today = None if as_of is None else _day(as_of)
    catalog = {source["source_id"]: source for source in sources}
    signals, cited = [], set()

    def signal(kind, filename, line, source_id, successor, evidence, limitation):
        signals.append(
            {
                "finding_kind": kind,
                "locator": {
                    "filename": filename,
                    "wiki_line": line,
                    "source_id": source_id,
                    "successor_source_id": successor,
                },
                "observed_knowledge_revision": knowledge_revision,
                "observed_corpus_revision": corpus_revision,
                "evidence": evidence,
                "limitation": limitation,
                "proposed_action": PROPOSED[kind],
                "model_invoked": False,
            }
        )

    for article in articles:
        filename, name = article["filename"], article["filename"][:120]
        citations = wiki.scan(
            article["content"],
            lambda source_id, start, end: {"source_id": source_id, "start_line": start, "end_line": end},
        )
        for citation in citations:
            source_id, start, end = citation["source_id"], citation["start_line"], citation["end_line"]
            cited.add(source_id)
            line, where = citation["wiki_line"], f"{name} line {citation['wiki_line']}"
            source = catalog.get(source_id)
            if source is None:
                signal(
                    "broken_reference_invalid_range",
                    filename,
                    line,
                    source_id,
                    None,
                    f"{where} cites {source_id}, which is not a source of this library.",
                    LOCATOR_ONLY,
                )
            elif source["status"] == "superseded":
                successor = source["successor_source_id"]
                signal(
                    "stale_reference_superseded",
                    filename,
                    line,
                    source_id,
                    successor,
                    f"{where} cites {source_id}, an edition superseded by {successor}.",
                    "A stale locator only: the article text is not judged false and is not edited here.",
                )
            elif source["status"] == "removed":
                signal(
                    "broken_reference_removed",
                    filename,
                    line,
                    source_id,
                    None,
                    f"{where} cites {source_id}, which the owner removed.",
                    "The derived text is the owner's to keep or clean; a removed original is never evidence.",
                )
            elif start < 1 or end < start or end > source["line_count"]:
                signal(
                    "broken_reference_invalid_range",
                    filename,
                    line,
                    source_id,
                    None,
                    f"{where} cites L{start}-L{end} of {source_id}, "
                    f"outside its 1-{source['line_count']} lines.",
                    LOCATOR_ONLY,
                )
    for source in sources:
        if source["status"] != "current":
            continue
        source_id = source["source_id"]
        if source_id not in cited:
            signal(
                "unreferenced_current_source",
                None,
                None,
                source_id,
                None,
                f"{source_id} is a current source that no Wiki article cites.",
                "Unreferenced is not a proven gap: no article has to cite every source.",
            )
        until = source["effective_until"]
        if until is not None and today is not None and _day(until) < today:
            signal(
                "declared_expiry_reached",
                None,
                None,
                source_id,
                None,
                f"{source_id} declares effective_until {until}, before as_of {as_of}.",
                "A declared date is metadata only; it does not prove the content false.",
            )
    if articles and not index_current:
        signal(
            "index_noncurrent",
            None,
            None,
            None,
            None,
            "The committed Wiki is not the one the QMD index holds.",
            "Rebuilt without a model by POST /index; this says nothing about the content.",
        )
    return {
        "schema_version": 1,
        "contract_type": "maintenance_health_report",
        "library_id": library_id,
        "mode": "inspect_only",
        "observed_knowledge_revision": knowledge_revision,
        "observed_corpus_revision": corpus_revision,
        "as_of": as_of,
        "mutated": False,
        "model_invoked": False,
        "signals": signals,
    }


def classify_query_failure_signal(problem_type: str) -> str:
    """F25: distinguish operational retrieval/runtime failure from knowledge absence (never a gap).

    ``operational_unavailable``: the knowledge could not be examined (runtime, index, persistence,
    admission or integrity); ``not_applicable``: the request itself was refused, so no knowledge
    was asked for. Neither is ever a finding about the knowledge.
    """
    kind = problem_type.removeprefix(PROBLEM_PREFIX) if isinstance(problem_type, str) else None
    if kind not in PROBLEMS:
        raise ValueError(f"not a public problem type: {problem_type!r}")
    return "operational_unavailable" if kind in OPERATIONAL else "not_applicable"


def plan_maintenance_apply(
    *,
    mode: str,
    library_id: str,
    expected_knowledge_revision: int,
    current_articles: dict[str, str],
    current_revision: int,
    authorized_scope: dict | None,
    change_set: dict | None,
) -> dict:
    """F25: evaluate inspect_only vs owner-authorized scoped apply with no-op idempotence.

    A plan, not a mutation: it names what an apply would change, what it would preserve byte for
    byte, whether a QMD rebuild would be needed and the resulting knowledge revision. ``inspect_only``
    never applies anything. An apply is refused (ValueError, nothing planned) when the expected
    revision is stale, no scope was authorized, or the change set is invalid for the authorized scope.
    """
    if mode not in ("inspect_only", "apply"):
        raise ValueError(f"unknown maintenance mode: {mode!r}")
    if not is_int(current_revision) or current_revision < 0:
        raise ValueError("the current knowledge revision is a non-negative integer")
    if not is_int(expected_knowledge_revision) or expected_knowledge_revision < 0:
        raise ValueError("the expected knowledge revision is a non-negative integer")
    if not isinstance(current_articles, dict):
        raise ValueError("the current Wiki is a mapping of file names to Markdown")
    if mode == "inspect_only":
        if change_set is not None:
            raise ValueError("inspect_only never applies a change set")
        return _plan("inspect_only", False, False, [], sorted(current_articles), current_revision)
    if expected_knowledge_revision != current_revision:
        raise ValueError("the expected knowledge revision is stale")
    if authorized_scope is None or change_set is None:
        raise ValueError("an apply needs an authorized scope and a change set")
    resulting = validate_change_set(
        change_set,
        library_id=library_id,
        current_articles=current_articles,
        current_revision=current_revision,
        authorized_scope=authorized_scope,
    )
    changed = frozenset(
        name
        for name in current_articles.keys() | resulting.keys()
        if current_articles.get(name) != resulting.get(name)
    )
    preserved = sorted((current_articles.keys() & resulting.keys()) - changed)
    return _plan(
        "apply",
        bool(changed),
        bool(changed),  # a real content change needs the index rebuilt; a no-op does not
        sorted(changed),
        preserved,
        current_revision + 1 if changed else current_revision,
    )


def _plan(mode, mutated, rebuild, changed, preserved, revision):
    return {
        "schema_version": 1,
        "contract_type": "maintenance_apply_plan",
        "mode": mode,
        "mutated": mutated,
        "rebuild_required": rebuild,
        "changed_filenames": changed,
        "preserved_filenames": preserved,
        "resulting_revision": revision,
    }
