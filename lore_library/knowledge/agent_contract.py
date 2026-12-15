"""Decision-independent contracts of the personal knowledge agent (LL-F38 / F39 / F40).

Pure functions over plain data: the closed mode-to-tool allowlist, the bounded operation context,
the outcome classification that never promotes a Wiki passage to a verified original, the scoped
maintenance change set and the replaceable runtime boundary. Domain policy, tool execution and
storage stay in the knowledge service; the JSON shapes are the ones of
specs/contracts/personal-knowledge-agent.schema.json.
"""

import re
from typing import Any, Protocol, runtime_checkable

from lore_library.knowledge.wiki import FILENAME, MAX_ARTICLE_BYTES

PERSONAL_QUERY = "personal_query"
MODE_TOOLS = {
    "generate": frozenset({"list_inputs", "read_input", "write_plan", "write_wiki", "read_wiki"}),
    "ask": frozenset({"search", "read_source"}),
    PERSONAL_QUERY: frozenset({"search", "read_source", "list_wiki", "read_wiki"}),
    "maintain": frozenset(
        {
            "list_inputs",
            "read_input",
            "list_wiki",
            "read_wiki",
            "search",
            "stage_wiki_upsert",
            "stage_wiki_delete",
        }
    ),
}
MODES = frozenset(MODE_TOOLS)
MUTATION_SCOPES = frozenset({"read_only", "full_plan", "selected_articles", "all_articles"})
OUTCOMES = ("source_grounded", "mixed_source_and_personal", "personal_wiki_only")
SOURCE_FIELDS = ("source_id", "filename", "version", "line_count")
CHANGE_SET_FIELDS = frozenset(
    {
        "schema_version",
        "contract_type",
        "library_id",
        "expected_knowledge_revision",
        "allowed_scope",
        "upserts",
        "deletes",
    }
)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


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
    """F38: the closed allowlist of service-owned tools for ``mode``; an unknown mode is refused."""
    if not isinstance(mode, str) or mode not in MODE_TOOLS:
        raise ValueError(f"unknown runtime mode: {mode!r}")
    return MODE_TOOLS[mode]


def modes_offering(tool: str) -> frozenset[str]:
    """Every mode whose allowlist offers ``tool``, derived from the one allowlist table."""
    return frozenset(mode for mode in MODE_TOOLS if tool in MODE_TOOLS[mode])


def classify_personal_query_outcome(
    *,
    mode: str,
    answer: str,
    source_refs: list[dict[str, Any]],
    wiki_refs: list[dict[str, Any]],
    run_ok: bool,
) -> dict[str, Any]:
    """F38: classify a finished turn by the references the service verified; never promote a WikiRef.

    ``mode`` is ``ask`` (strict: only verified originals ground an answer) or ``personal_query``
    (verified originals and Wiki passages are reported apart). A failed run or an empty answer
    carries no reference and no status but its own.
    """
    if mode not in ("ask", PERSONAL_QUERY):
        raise ValueError(f"unknown answer mode: {mode!r}")
    sources = [ref for ref in source_refs] if run_ok else []
    wiki = [ref for ref in wiki_refs] if run_ok and mode == PERSONAL_QUERY else []
    if not run_ok:
        status = "failed"
    elif not answer.strip() or not sources and not wiki:
        status = "insufficient_evidence"
    elif mode == "ask":
        status = "grounded"
    elif sources and wiki:
        status = "mixed_source_and_personal"
    elif wiki:
        status = "personal_wiki_only"
    else:
        status = "source_grounded"
    return {"grounding_status": status, "source_references": sources, "wiki_references": wiki}


def article_filename(name):
    return isinstance(name, str) and len(name) <= 120 and bool(FILENAME.fullmatch(name))


def owner_article(content):
    """An owner-written article is non-blank UTF-8 Markdown text without NUL, at most MAX_ARTICLE_BYTES."""
    if not isinstance(content, str) or not content.strip() or "\0" in content:
        return False
    try:
        return len(content.encode("utf-8")) <= MAX_ARTICLE_BYTES
    except UnicodeError:  # lone surrogates are not text PostgreSQL can store
        return False


def _scope(scope):
    """The filenames a scope authorizes: None for every article, else a non-empty set of valid names."""
    if not isinstance(scope, dict) or "kind" not in scope:
        raise ValueError("a scope is {kind: all_articles} or {kind: selected_articles, filenames}")
    if scope["kind"] == "all_articles":
        if set(scope) != {"kind"}:
            raise ValueError("all_articles takes no filenames")
        return None
    if scope["kind"] != "selected_articles" or set(scope) != {"kind", "filenames"}:
        raise ValueError("a scope is {kind: all_articles} or {kind: selected_articles, filenames}")
    names = scope["filenames"]
    if (
        not isinstance(names, list)
        or not names
        or not all(article_filename(name) for name in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("selected_articles names distinct valid articles")
    return frozenset(names)


def validate_change_set(
    change_set: dict[str, Any],
    *,
    library_id: str,
    current_articles: dict[str, str],
    current_revision: int,
    authorized_scope: dict[str, Any] | None,
) -> dict[str, str]:
    """The Wiki that ``change_set`` would produce, or ValueError; ``authorized_scope`` is the authority.

    The change set is a proposal: its own ``allowed_scope`` is audit data that can never widen the
    server-held ``authorized_scope`` (None: every article). A stale revision, another library, an
    unsafe or out-of-scope article, an article both edited and removed, an absent removal target,
    an oversize article or any other field (a source purge, for instance) refuses the whole set.
    Untouched articles keep their exact bytes.
    """
    if not isinstance(change_set, dict) or set(change_set) != CHANGE_SET_FIELDS:
        raise ValueError("a change set holds exactly its seven contract fields")
    if change_set["schema_version"] != 1 or change_set["contract_type"] != "maintenance_change_set":
        raise ValueError("not a maintenance change set")
    if change_set["library_id"] != library_id:
        raise ValueError("the change set names another library")
    expected = change_set["expected_knowledge_revision"]
    if not is_int(current_revision) or not is_int(expected) or expected != current_revision:
        raise ValueError("the change set expects another knowledge revision")
    _scope(change_set["allowed_scope"])
    allowed = None if authorized_scope is None else _scope(authorized_scope)
    upserts, deletes = change_set["upserts"], change_set["deletes"]
    if not isinstance(upserts, dict) or not isinstance(deletes, list):
        raise ValueError("upserts is an object and deletes a list")
    if not all(article_filename(name) for name in upserts) or not all(
        article_filename(name) for name in deletes
    ):
        raise ValueError("every changed article has a safe article file name")
    if len(set(deletes)) != len(deletes) or set(deletes) & set(upserts):
        raise ValueError("each article is changed once, as an edit or as a removal")
    if not all(owner_article(content) for content in upserts.values()):
        raise ValueError("an edited article is non-blank Markdown within the article limit")
    if any(name not in current_articles for name in deletes):
        raise ValueError("a removed article exists")
    if allowed is not None and not allowed >= set(upserts) | set(deletes):
        raise ValueError("a changed article lies outside the authorized scope")
    resulting = dict(current_articles)
    resulting.update(upserts)
    for name in deletes:
        del resulting[name]
    return resulting


def check_full_regeneration_guard(
    *, existing_articles: dict[str, Any], replacement_scope: str | None
) -> None:
    """F38: refuse implicit full replacement when a non-empty maintained Wiki already exists."""
    if existing_articles and replacement_scope != "full_replace":
        raise ValueError("replacing a non-empty Wiki needs replacement_scope = full_replace")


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
    """F39: the bounded context of one operation, as the service authorizes it.

    It names the operation, its library and run, the owner's instruction, the Wiki revision it
    starts from, the tools and mutation scope of the mode, and the library's sources as catalog
    metadata only (identity, file name, version, line count). Nothing a model proposes enters here,
    and no source or Wiki content does: that is untrusted tool data, framed as such.
    """
    tools = resolve_mode_tools(operation_kind)
    if mutation_scope not in MUTATION_SCOPES:
        raise ValueError(f"unknown mutation scope: {mutation_scope!r}")
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 4000:
        raise ValueError("the instruction is 1 to 4000 characters")
    if not all(isinstance(value, str) and UUID.fullmatch(value) for value in (library_id, run_id)):
        raise ValueError("library and run are named by UUID")
    if not is_int(wiki_revision) or wiki_revision < 0:
        raise ValueError("the Wiki revision is a non-negative integer")
    catalog = []
    for source in active_sources:
        if (
            not isinstance(source, dict)
            or set(source) != set(SOURCE_FIELDS)
            or not isinstance(source["source_id"], str)
            or not UUID.fullmatch(source["source_id"])
            or not isinstance(source["filename"], str)
            or not 1 <= len(source["filename"]) <= 255
            or not is_int(source["version"])
            or source["version"] < 1
            or not is_int(source["line_count"])
            or source["line_count"] < 1
        ):
            raise ValueError("a catalog source is {source_id, filename, version, line_count}")
        catalog.append({key: source[key] for key in SOURCE_FIELDS})
    return {
        "schema_version": 1,
        "contract_type": "operation_context",
        "operation_kind": operation_kind,
        "library_id": library_id,
        "run_id": run_id,
        "instruction": instruction,
        "wiki_revision": wiki_revision,
        "allowed_tools": sorted(tools),
        "mutation_scope": mutation_scope,
        "active_sources": catalog,
        "untrusted_data_framed": True,
    }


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
    try:
        adapter.prepare(settings)
        return adapter.run_turn(session, context, purpose=purpose, run_id=run_id)
    finally:
        adapter.close_session(session)
