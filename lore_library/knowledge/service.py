"""Knowledge service: orchestrates OpenCode, QMD and PostgreSQL for one library at a time.

Data boundaries:
- raw_source metadata (PostgreSQL) and its original bytes (managed root) are the authority.
- The Wiki changes only through one change-set transaction (direct owner edits, batch changes and
  generation alike): it advances knowledge_revision, and a generation also records the corpus
  revision it was computed from. Generation replaces the previous set only when the whole plan
  produced validly sourced articles.
- The QMD collection is rebuilt from the stored articles (disposable); a publication and the index
  operations are serialized so retrieval never mixes two committed snapshots.
- The model and the retrieval engine see exactly one library: every tool call is bound to a session
  whose token admits one library and one mode while the run is active.
- A personal query (LL #52) reads the same originals and the committed Wiki of one library and
  reports what it relied on as two strictly distinct kinds of reference: a verified original is a
  source reference; a Wiki passage is the owner's note, never a verified original.
"""

import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg import sql

from lore_library import sources
from lore_library.knowledge import opencode, wiki
from lore_library.knowledge import qmd as qmd_adapter
from lore_library.knowledge.agent_contract import (
    PERSONAL_QUERY,
    SOURCE_FIELDS,
    build_operation_context,
    classify_personal_query_outcome,
    is_int,
)
from lore_library.lifecycle import (
    compute_wiki_manifest,
    derive_freshness,
    validate_wiki_mutation_precondition,
)
from lore_library.problems import Problem
from lore_library.repository import knowledge_state

ARTICLE_COLUMNS = "filename, title, content, sha256, citations, unverified, created_at"
ARTICLE_KEYS = ("title", "content", "citations", "unverified")  # what a change set compares and writes
MAX_CONTEXT_LINES = 20
MAX_SPAN_LINES = 400
MAX_READ_LINES = 200
MAX_ATTEMPTS = 3
MAX_PROMPT_SOURCES = 200  # catalog entries of one personal query prompt; search reaches the rest
RUN_FAILURES = (opencode.OpenCodeError, OSError, RuntimeError)
CANONICAL = ("library_id", "source_id", "version", "filename", "start_line", "end_line", "content_sha256")
WIKI_REF = (
    "ref_kind",
    "library_id",
    "filename",
    "knowledge_revision",
    "content_sha256",
    "start_line",
    "end_line",
)
WIKI_REF_FIELDS = frozenset(WIKI_REF)
INSUFFICIENT_ANSWER = (
    "The library does not establish enough verified evidence to answer this question: "
    "the answer could not be grounded in original lines that were read."
)
QUERY_INSUFFICIENT_ANSWER = (
    "The library does not provide enough read evidence to answer this question: "
    "the answer could not be grounded in original lines or Wiki passages that were read."
)
FAILED_ANSWER = (
    "The answer could not be produced because the model run failed; no generated claim is returned."
)


@dataclass(frozen=True)
class Session:
    """One active model run: the token admits tool calls for this library and mode only."""

    token: str
    library_id: str
    mode: str


class PlanInvalid(ValueError):
    """The plan is not a whole, valid plan; no article is written for it."""


def slug(value):
    """File-name slug: lowercase letters, digits and single hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")[:40] or "topic"


def nonempty_text(value):
    return isinstance(value, str) and value.strip()


def canonical(result):
    return {key: result[key] for key in CANONICAL}


UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REF_FIELDS = {"source_id", "start_line", "end_line", "library_id", "version", "filename", "content_sha256"}


def parse_source_ref(ref, library_id):
    """(source_id, start_line, end_line, version | None, content_sha256 | None) of a schema-valid
    reference; anything else is invalid-input. Stems and filenames never identify a source."""
    if not isinstance(ref, dict) or set(ref) - REF_FIELDS:
        raise Problem("invalid-input")
    if not {"source_id", "start_line", "end_line"} <= set(ref):
        raise Problem("invalid-input")
    source_id, start, end = ref["source_id"], ref["start_line"], ref["end_line"]
    if not isinstance(source_id, str) or not UUID_PATTERN.fullmatch(source_id):
        raise Problem("invalid-input")
    if not is_int(start) or not is_int(end) or start < 1 or end < 1:
        raise Problem("invalid-input")
    version, digest, filename, owner = (
        ref.get(key) for key in ("version", "content_sha256", "filename", "library_id")
    )
    if version is not None and (not is_int(version) or version < 1):
        raise Problem("invalid-input")
    if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise Problem("invalid-input")
    if filename is not None and not isinstance(filename, str):
        raise Problem("invalid-input")
    if owner is not None and (not isinstance(owner, str) or owner != str(library_id)):
        raise Problem("invalid-input")
    return UUID(source_id), start, end, version, digest


def cites_missing_original(citations):
    """Whether any of these citations names an original the library no longer has.

    Such an article cannot be split safely from what it derived from the missing original. It is
    kept as history but left out of retrieval and of answers; other articles stay usable. The
    citation list is the result of ``KnowledgeService.verify_citations``.
    """
    return any(c["status"] != "verified" and c.get("error") == "source_not_found" for c in citations)


def covered(ranges, start, end):
    """Whether the successful reads ``ranges`` contain [start, end]; adjacent reads count together."""
    merged = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return any(first <= start and end <= last for first, last in merged)


class KnowledgeService:
    def __init__(self, repository, settings, store=None):
        self.repo = repository
        self.store = store  # managed original bytes; None when no source root is configured
        self.settings = settings  # model and QMD adapters; None when no runtime directory is configured
        self.sessions = {}  # token -> Session, only while a model run is active
        self._drafts = {}  # library_id -> {"plan": ..., "articles": {filename: content}}
        self._reads = {}  # library_id -> {source_id: [(start, end), ...]} of the active session's reads
        self._wiki_reads = {}  # library_id -> {filename: {"revision", "sha256", "ranges"}} of the same
        self._run_lock = threading.Lock()
        self._index_lock = threading.Lock()  # Wiki publication and every use of the QMD collection

    # -- dependencies and admission ----------------------------------------
    def require_model(self):
        if self.settings is None or not self.settings.model_ready():
            raise Problem("runtime-unavailable")

    def require_qmd(self):
        if not self.qmd_ready():
            raise Problem("runtime-unavailable")

    def qmd_ready(self):
        return self.settings is not None and self.settings.qmd_ready()

    def require_library(self, library_id, *, active=False):
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id, active=active)

    def _admit(self, library_id, mode):
        """Open a model session. One model run per service: the provider serves requests serially."""
        self.require_model()
        if not self._run_lock.acquire(blocking=False):
            raise Problem("runtime-busy")
        token = secrets.token_urlsafe(32)
        session = Session(token, str(library_id), mode)
        self.sessions[token] = session
        self._drafts[session.library_id] = {"plan": None, "articles": {}}
        return session

    def _release(self, session):
        self.sessions.pop(session.token, None)
        self._drafts.pop(session.library_id, None)
        self._reads.pop(session.library_id, None)
        self._wiki_reads.pop(session.library_id, None)
        self._run_lock.release()

    def _prepare_model(self):
        try:
            opencode.prepare(self.settings)
        except RUN_FAILURES as exc:
            raise Problem("runtime-unavailable") from exc

    def _run(self, session, prompt, name):
        """One OpenCode turn; a runtime that cannot run is reported, never faked."""
        try:
            return opencode.run(self.settings, session, prompt, name)
        except RUN_FAILURES as exc:
            raise Problem("runtime-unavailable") from exc

    # -- stored wiki --------------------------------------------------------
    def _state(self, conn, library_id):
        """The library's KnowledgeState from one connection; its ETag is "<knowledge_revision>"."""
        articles = conn.execute(
            "SELECT filename, content FROM public.wiki_article WHERE library_id = %s ORDER BY filename",
            (library_id,),
        ).fetchall()
        knowledge_revision, corpus_revision, generated = knowledge_state(conn, library_id)
        wiki_ = [{"filename": filename, "content": content} for filename, content in articles]
        return {
            "knowledge_revision": knowledge_revision,
            "corpus_revision": corpus_revision,
            "generation_corpus_revision": generated,
            "manifest_sha256": compute_wiki_manifest(wiki_),
            "freshness": derive_freshness(
                has_wiki=bool(wiki_), corpus_revision=corpus_revision, generation_corpus_revision=generated
            ),
        }

    def knowledge_state(self, library_id):
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id)
            return self._state(conn, library_id)

    def change_wiki(
        self, library_id, *, upserts, deletes=(), if_match=None, is_delete=False, generated=False
    ):
        """Apply one Wiki change set atomically, then synchronize the index in the same serialized step.

        ``upserts`` maps a filename to the owner's Markdown text, or for ``generated`` to the
        verified record of a generated article; a generated set also removes every stored article
        it no longer contains. Direct changes are bound to ``if_match`` (the knowledge_revision
        ETag) and refuse a removal of an absent article. Nothing changes and no revision advances
        for a byte-identical change set. Returns (KnowledgeState, index status or None, failure).
        """
        with self._index_lock:  # the change set and the rebuild of its index are one serialized step
            with self.repo.transaction(mutation=True) as conn:
                sources.require_library(conn, library_id, lock=True, active=True)
                revision, _, _ = knowledge_state(conn, library_id, tracked=True)
                if not generated:
                    validate_wiki_mutation_precondition(if_match, revision, is_delete=is_delete)
                stored = {
                    row[0]: row[1:]
                    for row in conn.execute(
                        "SELECT filename, title, content, citations, unverified "
                        "FROM public.wiki_article WHERE library_id = %s",
                        (library_id,),
                    ).fetchall()
                }
                removed = [name for name in stored if name not in upserts] if generated else list(deletes)
                if any(name not in stored for name in removed):
                    raise Problem("wiki-not-found")
                written = {}
                for name, item in upserts.items():
                    record = item if generated else self._owner_article(conn, library_id, name, item)
                    if stored.get(name) != tuple(record[key] for key in ARTICLE_KEYS):
                        written[name] = record
                if written or removed:
                    conn.execute(
                        "DELETE FROM public.wiki_article WHERE library_id = %s AND filename = ANY(%s)",
                        (library_id, list(written) + removed),
                    )
                    for name, record in written.items():
                        conn.execute(
                            "INSERT INTO public.wiki_article (library_id, filename, title, content, sha256, "
                            "citations, unverified) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (
                                library_id,
                                name,
                                record["title"][:300],
                                record["content"],
                                record["sha256"],
                                record["citations"],
                                record["unverified"],
                            ),
                        )
                    conn.execute(
                        "UPDATE public.library_knowledge_state "
                        "SET knowledge_revision = knowledge_revision + 1 WHERE library_id = %s",
                        (library_id,),
                    )
                if generated:
                    conn.execute(
                        "UPDATE public.library_knowledge_state "
                        "SET generation_corpus_revision = corpus_revision WHERE library_id = %s",
                        (library_id,),
                    )
                state = self._state(conn, library_id)
            index, error = self._index_state(library_id, rebuild=bool(written or removed))
        return state, index, error

    def _owner_article(self, conn, library_id, filename, content):
        """The stored record of an owner-written article: its heading is the title, citations verified."""
        citations = self.verify_citations(library_id, content, conn=conn)
        return {
            "title": wiki.title(filename, content),
            "content": content,
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "citations": len(citations),
            "unverified": sum(c["status"] != "verified" for c in citations),
        }

    def remove_source(self, library_id, source_id, if_match):
        # Serialize with publication and searches in this single-service candidate.
        # A failed refresh cannot restore access: status checks projected digests.
        with self._index_lock:
            state = sources.remove(self.repo, library_id, source_id, if_match)
            if self.affected_articles(library_id, source_id):
                self._index_state(library_id, rebuild=True)
            return state

    def articles(self, library_id, *, stored=False, conn=None):
        if conn is None:
            with self.repo.transaction() as conn:
                return self.articles(library_id, stored=stored, conn=conn)
        return self._article_projection(conn, library_id, stored)

    def _article_projection(self, conn, library_id, stored):
        sources.require_library(conn, library_id)
        rows = conn.execute(
            sql.SQL("SELECT {} FROM public.wiki_article WHERE library_id = %s ORDER BY filename").format(
                sql.SQL(ARTICLE_COLUMNS)
            ),
            (library_id,),
        ).fetchall()
        removed = (
            set()
            if stored
            else self.withdrawn(conn, library_id, {m[1] for row in rows for m in wiki.CITE.finditer(row[2])})
        )
        items = []
        for name, title, content, digest, count, unverified, created in rows:
            hidden = any(m[1] in removed for m in wiki.CITE.finditer(content))
            if hidden:
                title = "Source removed"
                content = "# Source removed\n\nPending independent support.\n"
                digest = hashlib.sha256(content.encode()).hexdigest()
            items.append(
                dict(
                    filename=name,
                    title=title,
                    content=content,
                    sha256=digest,
                    citations=count,
                    unverified=unverified,
                    created_at=created,
                    hidden=hidden,
                )
            )
        return items

    def list_articles(self, library_id):
        """Stored articles with their citation status as it is now.

        The counts are checked against the current originals on each listing. The stored ones were
        right when the article was written; a later removal of an original changes them. An article
        that cites a removed original also lists those originals in ``removed_sources``, which
        separates a withdrawal from a merely stale Wiki.
        """
        items = []
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id)
            for article in self.articles(library_id, stored=True):
                citations = self.verify_citations(library_id, article["content"], conn=conn)
                removed = self.withdrawn(conn, library_id, [c["source_id"] for c in citations])
                items.append(
                    {
                        "filename": article["filename"],
                        "title": "Source removed" if removed else article["title"],
                        "sha256": article["sha256"],
                        "citations": len(citations),
                        "unverified": sum(c["status"] != "verified" for c in citations),
                        "created_at": article["created_at"]
                        .isoformat(timespec="microseconds")
                        .replace("+00:00", "Z"),
                        "removed_sources": sorted(removed),
                    }
                )
        return {"items": items}

    @staticmethod
    def withdrawn(conn, library_id, cited):
        """The cited originals of this library that the owner has removed."""
        if not cited:
            return set()
        rows = conn.execute(
            "SELECT source_id FROM public.raw_source_lifecycle "
            "WHERE library_id = %s AND status = %s AND source_id = ANY(%s::uuid[])",
            (library_id, sources.REMOVED, list(cited)),
        ).fetchall()
        return {str(row[0]) for row in rows}

    def affected_articles(self, library_id, source_id):
        """How many stored articles cite this original."""
        with self.repo.transaction() as conn:
            return conn.execute(
                "SELECT count(*) FROM public.wiki_article "
                "WHERE library_id = %s AND position(%s IN content) > 0",
                (library_id, str(source_id)),
            ).fetchone()[0]

    def read_article(self, library_id, filename):
        for article in self.articles(library_id):
            if article["filename"] == filename:
                return article["content"]
        raise Problem("wiki-not-found")

    # -- citation verification (LL-F22) ------------------------------------
    def verify_citations(self, library_id, text, *, conn=None):
        """Citations of an article, each verified against the library's stored originals by UUID.

        Removed originals are not evidence: their citations stay unverified.
        """
        if conn is None:
            with self.repo.transaction() as conn:
                return self.verify_citations(library_id, text, conn=conn)
        catalog = {r["source_id"]: r for r in sources.catalog(conn, library_id)}
        integrity = {}

        def check(source_id, start, end):
            ref = {"source_id": source_id, "start_line": start, "end_line": end}
            record = catalog.get(source_id)
            if record is None:
                return {**ref, "status": "unverified", "error": "source_not_found"}
            if start < 1 or end < start:
                return {**ref, "status": "unverified", "error": "invalid_line_range"}
            if end > record["line_count"]:
                return {**ref, "status": "unverified", "error": "line_range_out_of_bounds"}
            if end - start + 1 > MAX_SPAN_LINES:
                return {**ref, "status": "unverified", "error": "range_too_large"}
            if record["source_id"] not in integrity:
                try:
                    sources.stored_bytes(
                        self.store,
                        library_id,
                        record["source_id"],
                        record["byte_size"],
                        record["content_sha256"],
                    )
                    integrity[record["source_id"]] = True
                except Problem:  # stored bytes no longer match the recorded digest
                    integrity[record["source_id"]] = False
            if not integrity[record["source_id"]]:
                return {**ref, "status": "unverified", "error": "content_hash_mismatch"}
            return {
                **ref,
                "status": "verified",
                "library_id": str(library_id),
                "filename": record["filename"],
                "version": record["version"],
                "content_sha256": record["content_sha256"],
            }

        return wiki.scan(text, check)

    def resolve(self, library_id, ref, context_lines=0):
        """Resolve a {source_id, start_line, end_line[, version, content_sha256]} reference.

        Schema-invalid input is 422. A schema-valid reference that is not intact evidence of this
        library is HTTP 200 ``failed`` without text; only a verified reference returns original lines.
        """
        failure = {"status": "failed", "content_hash_verified": False, "library_id": str(library_id)}
        source_id, start, end, version, digest = parse_source_ref(ref, library_id)
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id)
        sources.require_store(self.store)  # storage unavailable before any evidence is judged
        with self.repo.transaction() as conn:
            try:
                row = sources.find_source(conn, library_id, source_id)
            except Problem:  # unknown or of another library: indistinguishable, and no evidence either way
                return {
                    **failure,
                    "error": "source_not_found",
                    "message": "no source of this library matches the reference",
                }
            if row[sources.STATUS] == sources.REMOVED:
                return {  # the owner removed it: its original is no longer evidence of anything
                    **failure,
                    "error": "source_not_found",
                    "message": "the source was removed from this library",
                }
        base = {
            "source_id": str(source_id),
            "version": row[4],
            "filename": row[2],
            "library_id": str(library_id),
        }
        line_count = row[8]
        if start > end:
            return {**failure, "error": "invalid_line_range", "message": "need start_line <= end_line"}
        if end > line_count:
            return {
                **failure,
                "error": "line_range_out_of_bounds",
                "message": f"L{start}-L{end} is outside the source (1-{line_count} lines)",
            }
        if end - start + 1 > MAX_SPAN_LINES:
            return {
                **failure,
                "error": "range_too_large",
                "message": f"a reference spans at most {MAX_SPAN_LINES} lines",
            }
        if version is not None and version != row[4]:
            return {**failure, "error": "version_mismatch", "message": f"the source is version {row[4]}"}
        if digest is not None and digest != row[6]:
            return {
                **failure,
                "error": "content_hash_mismatch",
                "message": "the reference expects another content; the locator is stale",
            }
        try:
            metadata, data = sources.load_source(self.repo, self.store, library_id, source_id)
        except Problem:  # stored bytes fail their digest check: nothing is returned
            return {
                **failure,
                "error": "source_integrity_failure",
                "message": "the stored original is missing or no longer matches its digest",
            }
        lines = data.decode("utf-8").split("\n")
        if data.endswith(b"\n"):
            lines.pop()
        result = {
            **base,
            "start_line": start,
            "end_line": end,
            "content_sha256": metadata["sha256"],
            "status": "resolved",
            "line_count": line_count,
            "content_hash_verified": True,
            "text": "\n".join(lines[start - 1 : end]),
        }
        if context_lines:
            first, last = max(1, start - context_lines), min(line_count, end + context_lines)
            result.update(
                context="\n".join(lines[first - 1 : last]),
                context_start_line=first,
                context_end_line=last,
            )
        return result

    # -- runtime tool surface (bound to one session) -----------------------
    def tool_list_inputs(self, session):
        rows = [
            {"source_id": r["source_id"], "filename": r["filename"], "line_count": r["line_count"]}
            for r in sources.library_sources(self.repo, session.library_id)
        ]
        return {"count": len(rows), "inputs": rows}

    def tool_read_input(self, session, body):
        """Read at most 200 original lines of one source; the result names exactly what was returned."""
        if (
            not isinstance(body, dict)
            or not is_int(body.get("start_line"))
            or not is_int(body.get("end_line"))
        ):
            raise Problem("invalid-input")
        start = max(1, body["start_line"])
        end = min(body["end_line"], start + MAX_READ_LINES - 1)
        result = self.resolve(
            session.library_id, {"source_id": body.get("source_id"), "start_line": start, "end_line": end}
        )
        if result["status"] == "resolved":
            numbered = [f"{n}: {line}" for n, line in enumerate(result["text"].split("\n"), start)]
            result["text"] = "\n".join(numbered)
        return result

    def tool_resolve(self, session, body):
        """Read original lines while answering; a successful read is the session's read evidence."""
        result = self.resolve(session.library_id, body)
        if result["status"] == "resolved":
            self._reads.setdefault(session.library_id, {}).setdefault(result["source_id"], []).append(
                (result["start_line"], result["end_line"])
            )
        return result

    def tool_search(self, session, body):
        if not isinstance(body, dict) or "query" not in body or set(body) - {"query", "top_k"}:
            raise Problem("invalid-input")
        query = body["query"]
        top_k = body.get("top_k", 5)
        if not nonempty_text(query) or len(query) > 500 or not is_int(top_k) or not 1 <= top_k <= 20:
            raise Problem("invalid-input")
        return self.search(session.library_id, query.strip(), top_k)

    def tool_write_wiki(self, session, filename, content):
        if not isinstance(filename, str) or not wiki.FILENAME.match(filename):
            raise Problem("invalid-input")
        if not isinstance(content, str) or len(content) > wiki.MAX_ARTICLE_BYTES:
            raise Problem("invalid-input")
        self._drafts[session.library_id]["articles"][filename] = content
        return {"saved": filename, "bytes": len(content.encode("utf-8"))}

    def tool_read_wiki(self, session, filename):
        draft = self._drafts[session.library_id]["articles"].get(filename)
        if draft is None:
            raise Problem("wiki-not-found")
        return draft

    def tool_list_wiki(self, session):
        """The committed Wiki of the session's library as catalog metadata: never article content."""
        with self.repo.transaction() as conn:
            articles = self.articles(session.library_id, conn=conn)
            revision, _, _ = knowledge_state(conn, session.library_id)
        return {
            "knowledge_revision": revision,
            "count": len(articles),
            "articles": [
                {
                    "filename": a["filename"],
                    "title": a["title"],
                    "line_count": len(wiki.lines_of(a["content"])),
                    "citations": a["citations"],
                    "unverified": a["unverified"],
                }
                for a in articles
            ],
        }

    def tool_read_wiki_passage(self, session, filename, start, end):
        """Read at most MAX_READ_LINES lines of one committed article; the result names exactly what
        was returned.

        The reference is the canonical WikiRef of the passage: the article, the knowledge revision
        and the digest of the content it was read from, and the inclusive lines. A successful read
        is the session's Wiki read evidence, bound to that revision and digest.
        """
        if not is_int(start) or not is_int(end) or start < 1 or end < start:
            raise Problem("invalid-input")
        with self.repo.transaction() as conn:
            row = next(
                (
                    (a["content"],)
                    for a in self.articles(session.library_id, conn=conn)
                    if a["filename"] == filename and not a["hidden"]
                ),
                None,
            )
            revision, _, _ = knowledge_state(conn, session.library_id)
        if row is None:
            raise Problem("wiki-not-found")
        lines = wiki.lines_of(row[0])
        if end > len(lines) or end - start + 1 > MAX_READ_LINES:
            raise Problem("invalid-input")
        digest = hashlib.sha256(row[0].encode("utf-8")).hexdigest()
        read = self._wiki_reads.setdefault(session.library_id, {}).setdefault(
            filename, {"revision": revision, "sha256": digest, "ranges": []}
        )
        if (read["revision"], read["sha256"]) != (revision, digest):
            read.update(revision=revision, sha256=digest, ranges=[])  # the article changed in between
        read["ranges"].append((start, end))
        return {
            "reference": {
                "ref_kind": "wiki_passage",
                "library_id": session.library_id,
                "filename": filename,
                "knowledge_revision": revision,
                "content_sha256": digest,
                "start_line": start,
                "end_line": end,
            },
            "text": "\n".join(lines[start - 1 : end]),
        }

    def tool_write_plan(self, session, plan):
        """Keep the plan as written; generation validates it as a whole before any article."""
        self._drafts[session.library_id]["plan"] = plan
        return {"saved": True}

    # -- index and search (LL-F20) -----------------------------------------
    def _index_status(self, library_id, articles):
        return qmd_adapter.status(self.settings, library_id, articles)

    def index_status(self, library_id):
        self.require_qmd()
        with self._index_lock:
            articles = self.articles(library_id)
            try:
                return self._index_status(library_id, articles)
            except qmd_adapter.QmdError as exc:
                raise Problem("runtime-unavailable") from exc

    def build_index(self, library_id):
        self.require_library(library_id, active=True)
        self.require_qmd()
        with self._index_lock:
            articles = self.articles(library_id)
            try:
                return qmd_adapter.build(self.settings, library_id, articles)
            except qmd_adapter.QmdError as exc:
                raise Problem("runtime-unavailable") from exc

    def _index_state(self, library_id, *, rebuild):
        """(index status or None, failure code or None) of the stored Wiki, for a change set.

        A failed rebuild leaves the index not current and is reported, never raised: the Wiki is
        committed either way. Without a rebuild only the current status is read.
        """
        if not self.qmd_ready():
            return None, "runtime-unavailable"
        try:
            articles = self.articles(library_id)
            if rebuild:
                return qmd_adapter.build(self.settings, library_id, articles), None
            return self._index_status(library_id, articles), None
        except RUN_FAILURES:
            return None, "index-build-failed"

    def _ranked_candidates(self, library_id, query, top_k, size):
        """Fetch the normal page first. Expand only if the caller exhausts it."""
        seen = set()
        limit = top_k
        while True:
            try:
                page = qmd_adapter.search(self.settings, library_id, query, limit)
            except qmd_adapter.QmdError as exc:
                raise Problem("runtime-unavailable") from exc
            for hit in page:
                if hit["filename"] not in seen:
                    seen.add(hit["filename"])
                    yield hit
            if len(page) < limit or limit >= size:
                return
            limit = min(size, 2 * limit)

    def search(self, library_id, query, top_k):
        with self._index_lock:
            articles = {a["filename"]: a for a in self.articles(library_id)}  # unknown library: 404
            sources.require_store(self.store)  # verified references need the originals
            self.require_qmd()
            try:
                current = self._index_status(library_id, list(articles.values()))["current"]
            except qmd_adapter.QmdError as exc:
                raise Problem("runtime-unavailable") from exc
            if not current:
                raise Problem("index-missing")
            hits = []
            # Preserve engine ranks while filling holes left by filtered hits.
            for raw in self._ranked_candidates(library_id, query, top_k, len(articles)):
                article = articles.get(raw["filename"])
                if article is None or article.get("hidden"):
                    continue
                citations = self.verify_citations(library_id, article["content"])
                if cites_missing_original(citations):
                    continue  # left without an original it cites: kept as history, not retrieved
                inside = [c for c in citations if raw["start_line"] <= c["wiki_line"] <= raw["end_line"]]
                good = [c for c in inside if c["status"] == "verified"]
                refs = {}
                for citation in good:
                    refs.setdefault(
                        (citation["source_id"], citation["start_line"], citation["end_line"]), citation
                    )
                hits.append(
                    {
                        "hit_id": f"qmd:{raw['rank']}",
                        "original_rank": raw["rank"],
                        "score": {"value": raw["score"], "semantics": "bm25"},
                        "title": article["title"],
                        "snippet": raw["snippet"],
                        "document": {
                            "filename": article["filename"],
                            "start_line": raw["start_line"],
                            "end_line": raw["end_line"],
                        },
                        "mapping_status": "missing"
                        if not good
                        else ("mapped" if len(good) == len(inside) else "partial"),
                        "source_refs": [canonical(c) for c in refs.values()],
                    }
                )
                if len(hits) == top_k:
                    break
        return {"query": query, "engine": "qmd", "mode": "bm25", "hits": hits}

    # -- AI Wiki generation (LL-F19) ---------------------------------------
    def generate(self, library_id):
        self.require_library(library_id, active=True)
        sources.require_store(self.store)
        self.require_model()
        if not sources.library_sources(self.repo, library_id):
            raise Problem("invalid-input")  # nothing to generate from
        session = self._admit(library_id, "generate")
        started = time.time()
        report = {
            "model": self.settings.model,
            "articles": [],
            "unverified_before_repair": 0,
            "runs": [],
            "status": "incomplete",
            "published": False,
            "planned_count": 0,
            "saved_count": 0,
            "completed_count": 0,
        }
        try:
            self._prepare_model()
            self._generate(session, report)
        finally:
            self._release(session)
        report["duration_s"] = round(time.time() - started, 2)
        self._keep(library_id, "generate", report)
        return report

    def _plan(self, session, report):
        """The planned (filename, topic) pairs of a valid whole plan; raises PlanInvalid otherwise."""
        draft = self._drafts[session.library_id]
        trace = self._run(session, wiki.PLAN_PROMPT, "wiki-plan")
        report["runs"].append(opencode.public(trace))
        plan = draft["plan"] if trace["ok"] else None
        proposed = plan.get("topics") if isinstance(plan, dict) else None
        report["planned_count"] = len(proposed) if isinstance(proposed, list) else 0
        if not trace["ok"]:
            raise PlanInvalid("the planning run failed")
        if not isinstance(proposed, list) or not proposed:
            raise PlanInvalid("the plan has no topics")
        known = {r["source_id"] for r in sources.library_sources(self.repo, session.library_id)}
        planned, names = [], set()
        for position, topic in enumerate(proposed, 1):
            if not isinstance(topic, dict) or not nonempty_text(topic.get("title")):
                raise PlanInvalid(f"topic {position} has no title")
            if not nonempty_text(topic.get("scope")):
                raise PlanInvalid(f"topic {position} ('{topic['title'].strip()[:80]}') has no scope")
            listed = topic.get("sources")
            if not isinstance(listed, list) or not listed:
                raise PlanInvalid(f"topic {position} ('{topic['title'].strip()[:80]}') names no source")
            if any(not isinstance(s, str) or s not in known for s in listed):
                raise PlanInvalid(
                    f"topic {position} ('{topic['title'].strip()[:80]}') names a source outside this library"
                )
            identity = slug(topic.get("slug") or topic["title"])
            filename = f"{position:02d}-{identity}.md"
            if not wiki.FILENAME.match(filename) or identity in names:
                raise PlanInvalid(f"two topics share the article identity {identity}")
            names.add(identity)
            planned.append((filename, topic))
        return planned

    def _generate(self, session, report):
        try:
            planned = self._plan(session, report)
        except PlanInvalid as exc:
            report["failure_reason"] = str(exc)
            return
        names = [filename for filename, _ in planned]
        verified, records = {}, []
        for filename, topic in planned:
            record = self._write_article(session, filename, topic, names, report)
            if record is None:
                continue
            records.append(record)
            if record["ok"]:
                verified[filename] = record
        report["saved_count"] = len(records)
        report["completed_count"] = len(verified)
        report["articles"] = [
            {
                key: record[key]
                for key in ("filename", "title", "sources", "citations", "unverified", "attempts", "degraded")
            }
            for record in records
        ]
        if len(verified) != len(planned):
            missing = [name for name in names if name not in verified]
            report["failure_reason"] = "articles not delivered as validly sourced text: " + ", ".join(missing)
            return  # the previous Wiki and its index stay untouched
        _, index, error = self.change_wiki(session.library_id, upserts=verified, generated=True)
        if index is not None:
            report["index"] = index
        else:
            report["index_error"] = error
        report.update(status="complete", published=True)

    def _write_article(self, session, filename, topic, peers, report):
        """Write, verify, repair and retry one article (at most MAX_ATTEMPTS runs).

        A run that saves nothing is never repeated with the same prompt: the next attempt is a
        differently framed request. Returns the record of the last saved draft, with ``ok`` telling
        whether it is validly sourced; None when no text was ever saved.
        """
        draft = self._drafts[session.library_id]
        fields = dict(
            filename=filename,
            title=topic["title"],
            scope=topic["scope"],
            sources=", ".join(topic["sources"]),
            peers=", ".join(peers),
        )
        prompt = wiki.ARTICLE_PROMPT.format(**fields)
        record, previous = None, draft["articles"].get(filename)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            trace = self._run(session, prompt, f"wiki-{filename[:-3]}-a{attempt}")
            report["runs"].append(opencode.public(trace))
            written = draft["articles"].get(filename)
            if written is None or written is previous:
                if attempt == 1:
                    prompt = wiki.RETRY_PROMPT.format(**fields)
                elif attempt == 2:
                    prompt = wiki.FOCUSED_PROMPT.format(**fields)
                continue
            previous = written
            citations = self.verify_citations(session.library_id, written)
            bad = [c for c in citations if c["status"] != "verified"]
            if attempt == 1:
                report["unverified_before_repair"] += len(bad)
            record = {
                "filename": filename,
                "title": topic["title"],
                "sources": list(topic["sources"]),
                "content": written,
                "sha256": hashlib.sha256(written.encode("utf-8")).hexdigest(),
                "citations": len(citations),
                "unverified": len(bad),
                "attempts": attempt,
                "degraded": False,  # the scope is never reduced: every attempt asks for it in full
                "ok": not bad and bool(citations),
            }
            if record["ok"]:
                break
            problems = "\n".join(f"- line {c['wiki_line']}: {c['citation']} -> {c['error']}" for c in bad)
            prompt = wiki.REPAIR_PROMPT.format(
                filename=filename,
                scope=topic["scope"],
                problems=problems or "- no citation found in the article",
            )
        return record

    # -- evidence-grounded answers -----------------------------------------
    def _answer_revision(self, library_id):
        # Scoped to one library. No transaction or index lock spans a model turn.
        with self.repo.transaction() as conn:
            return knowledge_state(conn, library_id)

    def ask(self, library_id, question):
        self.require_library(library_id, active=True)
        sources.require_store(self.store)
        self.require_model()
        self.require_qmd()
        with self._index_lock:
            revision = self._answer_revision(library_id)
            articles = self.articles(library_id)  # unknown library: library-not-found
            try:
                current = bool(articles) and self._index_status(library_id, articles)["current"]
            except qmd_adapter.QmdError as exc:
                raise Problem("runtime-unavailable") from exc
        if not current:
            raise Problem("index-missing")
        session = self._admit(library_id, "ask")
        started = time.time()
        try:
            self._prepare_model()  # A manually written Wiki may never have run generate.
            trace = self._run(session, wiki.ASK_PROMPT.format(question=question), "ask")
        finally:
            reads = self._reads.pop(session.library_id, {})
            self._release(session)
        answer, references = self._split_refs(trace["text"])
        status, grounded = "failed", []
        run_ok = trace["ok"] and trace["finish_reason"] != "length"
        if run_ok:
            # Each reported reference is verified again, independently of the model text, and must be
            # wholly covered by original ranges this session actually read.
            status = "grounded"
            for ref in references:
                try:
                    result = self.resolve(library_id, ref)
                except Problem:  # schema-invalid reference: no evidence
                    result = None
                if (
                    result is None
                    or result["status"] != "resolved"
                    or not covered(
                        reads.get(result["source_id"], []), result["start_line"], result["end_line"]
                    )
                ):
                    status = "insufficient_evidence"
                    break
                grounded.append(canonical(result))
            # A model can read more than it cites. Reject the entire reply on a concurrent
            # change, even if every reported citation remains resolvable.
            with self._index_lock:
                if not answer or not grounded or self._answer_revision(library_id) != revision:
                    status = "insufficient_evidence"
        if status != "grounded":  # no unverified model claim or reference leaves the service
            answer = FAILED_ANSWER if status == "failed" else INSUFFICIENT_ANSWER
            grounded = []
        result = {
            "question": question,
            "answer": answer,
            "references": grounded,
            "run_ok": run_ok,
            "grounding_status": status,
            "model_calls": trace["steps"],
            "usage": trace["usage"],
            "duration_s": round(time.time() - started, 2),
        }
        self._keep(library_id, "ask", result)
        return result

    # -- personal knowledge query (LL #52) ---------------------------------
    def personal_query(self, library_id, question):
        """Answer one owner question from the originals and the committed Wiki of one library.

        Separate from the strict ask: a Wiki passage grounds as the owner's note, reported in
        ``wiki_references``, never as a verified original. The service fixes the scope (the path's
        library, its sources and its committed Wiki) and the mode is read-only; the model only
        chooses what to read. Every reference the model reports is verified again against what this
        session actually read, so one reference that is not such evidence voids the whole answer.
        """
        self.require_library(library_id, active=True)
        self.require_model()
        revision = self._answer_revision(library_id)
        context = self._query_context(library_id, question)
        session = self._admit(library_id, PERSONAL_QUERY)
        try:
            self._prepare_model()
            trace = self._run(session, self._query_prompt(context), PERSONAL_QUERY)
        finally:
            reads = self._reads.pop(session.library_id, {})
            wiki_reads = self._wiki_reads.pop(session.library_id, {})
            self._release(session)
        answer, references = self._split_refs(trace["text"])
        run_ok = trace["ok"] and trace["finish_reason"] != "length"
        evidence = self._query_evidence(library_id, references, reads, wiki_reads) if run_ok else None
        if self._answer_revision(library_id) != revision:
            evidence = None
        # One claimed reference that is not evidence of this session's reads voids them all.
        source_refs, wiki_refs = evidence if evidence is not None else ([], [])
        outcome = classify_personal_query_outcome(
            mode=PERSONAL_QUERY,
            answer=answer,
            source_refs=source_refs,
            wiki_refs=wiki_refs,
            run_ok=run_ok,
        )
        status = outcome["grounding_status"]
        if status == "failed":
            answer = FAILED_ANSWER
        elif status == "insufficient_evidence":
            answer = QUERY_INSUFFICIENT_ANSWER
        result = {
            "schema_version": 1,
            "contract_type": "personal_query_result",
            "mode": PERSONAL_QUERY,
            "question": question,
            "answer": answer,
            "grounding_status": status,
            "source_references": outcome["source_references"],
            "wiki_references": outcome["wiki_references"],
            "run_ok": run_ok,
        }
        # Report only server-controlled state. User text, answers, model fields and
        # references have the lifetime of the request, including unsuccessful runs.
        self._keep(
            library_id,
            PERSONAL_QUERY,
            {
                "schema_version": 1,
                "mode": PERSONAL_QUERY,
                "grounding_status": status,
                "run_ok": bool(run_ok),
            },
        )
        return result

    def _query_context(self, library_id, question):
        """The server-authorized context of one personal query: the library, the owner's question, the
        Wiki revision the query starts from and the catalog of the library's sources."""
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id)
            revision, _, _ = knowledge_state(conn, library_id)
            catalog = sources.catalog(conn, library_id)
        return build_operation_context(
            instruction=question,
            operation_kind=PERSONAL_QUERY,
            library_id=str(library_id),
            run_id=str(uuid4()),
            wiki_revision=revision,
            active_sources=[{key: source[key] for key in SOURCE_FIELDS} for source in catalog],
            mutation_scope="read_only",
        )

    @staticmethod
    def _query_prompt(context):
        catalog = context["active_sources"]
        listed = json.dumps(catalog[:MAX_PROMPT_SOURCES], ensure_ascii=False)
        if len(catalog) > MAX_PROMPT_SOURCES:
            listed += f" (the first {MAX_PROMPT_SOURCES} of {len(catalog)}; search reaches the rest)"
        return wiki.PERSONAL_QUERY_PROMPT.format(sources=listed, question=context["instruction"])

    def _query_evidence(self, library_id, references, reads, wiki_reads):
        """(source_references, wiki_references) a personal query may report, or None when any claimed
        reference is not evidence of what the session read."""
        source_refs, wiki_refs = [], []
        for ref in references:
            if isinstance(ref, dict) and "ref_kind" in ref:
                wiki_ref = self._wiki_reference(library_id, ref, wiki_reads)
                if wiki_ref is None:
                    return None
                wiki_refs.append(wiki_ref)
                continue
            # Each reported source reference is verified again, independently of the model text, and
            # must be wholly covered by original ranges this session actually read.
            try:
                result = self.resolve(library_id, ref)
            except Problem:  # schema-invalid reference: no evidence
                result = None
            if (
                result is None
                or result["status"] != "resolved"
                or not covered(reads.get(result["source_id"], []), result["start_line"], result["end_line"])
            ):
                return None
            source_refs.append(canonical(result))
        return source_refs, wiki_refs

    def _wiki_reference(self, library_id, ref, wiki_reads):
        """The canonical WikiRef a claimed reference names, or None. It must be a WikiRef of this
        library whose revision, digest and lines are those of a passage this session actually read,
        and that passage must still be the committed one."""
        if (
            not isinstance(ref, dict)
            or set(ref) != WIKI_REF_FIELDS
            or ref["ref_kind"] != "wiki_passage"
            or ref["library_id"] != str(library_id)
            or not isinstance(ref["filename"], str)
            or not wiki.FILENAME.fullmatch(ref["filename"])
            or not is_int(ref["knowledge_revision"])
            or not isinstance(ref["content_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", ref["content_sha256"])
            or not is_int(ref["start_line"])
            or not is_int(ref["end_line"])
            or ref["start_line"] < 1
            or ref["end_line"] < ref["start_line"]
        ):
            return None
        read = wiki_reads.get(ref["filename"])
        if (
            read is None
            or (read["revision"], read["sha256"]) != (ref["knowledge_revision"], ref["content_sha256"])
            or not covered(read["ranges"], ref["start_line"], ref["end_line"])
        ):
            return None
        with self.repo.transaction() as conn:
            row = conn.execute(
                "SELECT content FROM public.wiki_article WHERE library_id = %s AND filename = %s",
                (library_id, ref["filename"]),
            ).fetchone()
            revision, _, _ = knowledge_state(conn, library_id)
        if row is None or (revision, hashlib.sha256(row[0].encode("utf-8")).hexdigest()) != (
            ref["knowledge_revision"],
            ref["content_sha256"],
        ):
            return None  # the Wiki changed since the passage was read
        return {key: ref[key] for key in WIKI_REF}

    def _keep(self, library_id, kind, payload):
        """Keep a copy of a model run's result in the runtime directory: a run outlives its client."""
        try:
            directory = self.settings.runtime_dir / "reports" / str(library_id)
            directory.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%dT%H%M%S")
            (directory / f"{stamp}-{kind}.json").write_text(
                json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            pass  # the report is a convenience copy; the stored wiki is the record

    @staticmethod
    def _split_refs(text):
        """Answer text and the list behind the model's final ``REFS:`` line; unusable means none."""
        marker = text.rfind("REFS:")
        if marker < 0:
            return text.strip(), []
        answer = text[:marker].strip()
        try:
            refs = json.loads(text[marker + 5 :].strip())
        except ValueError:
            return answer, []
        if not isinstance(refs, list) or not all(isinstance(r, dict) for r in refs):
            return answer, []
        return answer, refs
