"""Knowledge service: orchestrates OpenCode, QMD and PostgreSQL for one library at a time.

Data boundaries:
- raw_source metadata (PostgreSQL) and its original bytes (managed root) are the authority.
- AI Wiki articles are written by the model and replace the previous set in one transaction only when
  the whole plan produced validly sourced articles.
- The QMD collection is rebuilt from the stored articles (disposable); a publication and the index
  operations are serialized so retrieval never mixes two committed snapshots.
- The model and the retrieval engine see exactly one library: every tool call is bound to a session
  whose token admits one library and one mode while the run is active.
"""

import contextvars
import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from psycopg import sql

from lore_library import sources
from lore_library.evaluation import capture as capture_adapter
from lore_library.knowledge import evidence, opencode, wiki
from lore_library.knowledge import qmd as qmd_adapter
from lore_library.problems import Problem

ARTICLE_COLUMNS = "filename, title, content, sha256, citations, unverified, created_at"
MAX_CONTEXT_LINES = 20
MAX_SPAN_LINES = 400
MAX_ARTICLE_BYTES = 262144
MAX_READ_LINES = 200
MAX_ATTEMPTS = 3
RUN_FAILURES = (opencode.OpenCodeError, OSError, RuntimeError)
CANONICAL = ("library_id", "source_id", "version", "filename", "start_line", "end_line", "content_sha256")
INSUFFICIENT_ANSWER = (
    "The library does not establish enough verified evidence to answer this question: "
    "the answer could not be grounded in original lines that were read."
)
FAILED_ANSWER = (
    "The answer could not be produced because the model run failed; no generated claim is returned."
)
# The session whose Ask turn is currently running a tool search; a direct (HTTP) search has none.
_TOOL_SESSION = contextvars.ContextVar("lore_library_tool_search_session", default=None)


@dataclass(frozen=True)
class Session:
    """One active model run: the token admits tool calls for this library and mode only."""

    token: str
    library_id: str
    mode: str
    operation: "_Operation | None" = None
    # Actual tool evidence of this run, kept only while private capture covers the library.
    capture: dict | None = field(default=None, compare=False, repr=False)


class _Operation:
    """Per-admitted-session collector of normalized turn summaries (TR-01..06).

    Bound to one admitted Session, never shared across libraries. Each attempted adapter invocation
    gets a distinct ``run_id``; retries of one logical turn reference the immediately preceding
    attempt. The immutable record is finalized once on the admitted terminal path.
    """

    FINISH = frozenset({"stop", "tool-calls", "length", "error"})

    def __init__(self, library_id, kind, started_mono, adapter):
        self.library_id = library_id
        self.kind = kind
        self.operation_id = str(uuid4())
        self.started_at = _utc_now()
        self.started_mono = started_mono
        self.adapter = adapter
        self.turns: list[dict] = []
        self._last_attempt: dict[str, dict] = {}  # logical turn name -> immediately preceding attempt
        self.record_ref = None  # reference of the published record, once it exists

    def begin(self, purpose, name, started_mono, started_at):
        """Allocate the identity of one attempted adapter invocation before it is launched.

        A retry of the same logical turn (same turn name) references its immediately preceding
        attempt; a different article or the plan starts again at attempt 1 with no parent.
        """
        previous = self._last_attempt.get(name)
        turn = {
            "run_id": str(uuid4()),
            "purpose": purpose,
            "attempt": (previous["attempt"] + 1) if previous else 1,
            "previous_run_id": previous["run_id"] if previous else None,
            "started_at": started_at,
            "ended_at": None,
            "duration_ms": None,
            "launched": True,
            "outcome": "unknown",
            "steps": None,
            "tool_calls": None,
            "finish_reason": None,
            "usage": _usage_evidence({}),
        }
        self.turns.append(turn)
        self._last_attempt[name] = turn
        return turn

    def _end(self, turn, started_mono):
        turn["ended_at"] = _utc_now()
        turn["duration_ms"] = max(0, int((time.monotonic() - started_mono) * 1000))

    def complete(self, turn, started_mono, trace):
        """Fill one launched turn from the adapter's actual trace."""
        finish = trace["finish_reason"]
        turn.update(
            outcome="completed" if trace["ok"] else "failed",
            steps=trace["steps"],
            tool_calls=trace["tool_calls"],
            finish_reason=finish if finish in self.FINISH else ("other" if finish else None),
            usage=_usage_evidence(trace),
        )
        self._end(turn, started_mono)

    def abort(self, turn, started_mono):
        """An invocation that raised: launched, but its steps, calls and usage were not observed."""
        self._end(turn, started_mono)

    def finalize(self, outcome, problem_type=None):
        """Return the immutable record for this operation."""
        return {
            "schema_version": 1,
            "artifact_type": "operation",
            "operation_id": self.operation_id,
            "library_id": self.library_id,
            "kind": self.kind,
            "started_at": self.started_at,
            "ended_at": _utc_now(),
            "duration_ms": max(0, int((time.monotonic() - self.started_mono) * 1000)),
            "outcome": outcome,
            "problem_type": problem_type,
            "adapter": self.adapter,
            "turns": self.turns,
        }


def _utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _resolved(result):
    return isinstance(result, dict) and result.get("status") == "resolved"


def _distinct(snapshots):
    """Snapshots by digest, first occurrence first."""
    seen, kept = set(), []
    for snapshot in snapshots:
        if snapshot["snapshot_sha256"] not in seen:
            seen.add(snapshot["snapshot_sha256"])
            kept.append(snapshot)
    return kept


USAGE_KEYS = ("input", "output", "reasoning", "cache_read", "cache_write")


def _usage_evidence(trace):
    """The measured usage counters of a trace; zero counters when the adapter reported none.

    A trace without usage evidence (an adapter that never reported usage, or a test double) is
    recorded as five zero counters so record-keeping can never fail the model run itself.
    """
    zero = {"observed_sum": None, "reported_steps": 0, "observed_steps": 0}
    counters = trace.get("usage_evidence")
    if not isinstance(counters, dict):
        counters = {}
    return {key: dict(counters.get(key, zero)) for key in USAGE_KEYS}


def _turn_purpose(name, mode):
    """The closed turn purpose for one adapter invocation."""
    if mode == "ask":
        return "answer"
    return "plan" if name == "wiki-plan" else "article"


def _snapshot_of(articles):
    return capture_adapter.build_snapshot(
        [{"filename": a["filename"], "content": a["content"]} for a in articles]
    )


def _turn_key(name):
    """The logical turn an invocation belongs to: an article's retries share its name minus ``-aN``."""
    return name.rsplit("-a", 1)[0]


class PlanInvalid(ValueError):
    """The plan is not a whole, valid plan; no article is written for it."""


def slug(value):
    """File-name slug: lowercase letters, digits and single hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")[:40] or "topic"


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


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
        self._reads = {}  # library_id -> {source_id: [(start, end), ...]} of the active ask session
        self._run_lock = threading.Lock()
        self._index_lock = threading.Lock()  # Wiki publication and every use of the QMD collection

    # -- dependencies and admission ----------------------------------------
    def require_model(self):
        if self.settings is None or not self.settings.model_ready():
            raise Problem("runtime-unavailable")

    def require_qmd(self):
        if self.settings is None or not self.settings.qmd_ready():
            raise Problem("runtime-unavailable")

    def require_library(self, library_id, *, active=False):
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id, active=active)

    def _admit(self, library_id, mode):
        """Open a model session. One model run per service: the provider serves requests serially."""
        self.require_model()
        if not self._run_lock.acquire(blocking=False):
            raise Problem("runtime-busy")
        try:
            opencode.prepare(self.settings)
        except opencode.OpenCodeError as exc:
            self._run_lock.release()
            raise Problem("runtime-unavailable") from exc
        except BaseException:
            self._run_lock.release()
            raise
        token = secrets.token_urlsafe(32)
        collector = {"reads": [], "retrievals": []} if self._capture_for(str(library_id)) else None
        session = Session(
            token,
            str(library_id),
            mode,
            _Operation(str(library_id), mode, time.monotonic(), self._adapter_identity()),
            collector,
        )
        self.sessions[token] = session
        self._drafts[session.library_id] = {"plan": None, "articles": {}}
        return session

    def _capture_for(self, library_id):
        """The private capture configuration when it covers this library, else ``None``."""
        capture = self.settings.capture if self.settings is not None else None
        return capture if capture and capture["library_id"] == str(library_id) else None

    def _release(self, session):
        self.sessions.pop(session.token, None)
        self._drafts.pop(session.library_id, None)
        self._reads.pop(session.library_id, None)
        self._run_lock.release()

    def _run(self, session, prompt, name):
        """One OpenCode turn; a runtime that cannot run is reported, never faked."""
        started_mono, started_at = time.monotonic(), _utc_now()
        turn = session.operation.begin(
            _turn_purpose(name, session.mode), _turn_key(name), started_mono, started_at
        )
        try:
            trace = opencode.run(self.settings, session, prompt, name)
        except BaseException as exc:
            session.operation.abort(turn, started_mono)
            if isinstance(exc, RUN_FAILURES):
                raise Problem("runtime-unavailable") from exc
            raise
        session.operation.complete(turn, started_mono, trace)
        return trace

    def _adapter_identity(self):
        """Nonsecret model adapter identity for the operation record."""
        limit = self.settings.output_limit
        return {
            "name": "opencode",
            "version": None,
            "model": self.settings.model,
            "variant": self.settings.variant if self.settings.variant in ("low",) else None,
            "output_limit": limit if isinstance(limit, int) and not isinstance(limit, bool) else None,
        }

    # -- stored wiki --------------------------------------------------------
    def articles(self, library_id):
        with self.repo.transaction() as conn:
            sources.require_library(conn, library_id)
            rows = conn.execute(
                sql.SQL("SELECT {} FROM public.wiki_article WHERE library_id = %s ORDER BY filename").format(
                    sql.SQL(ARTICLE_COLUMNS)
                ),
                (library_id,),
            ).fetchall()
        return [
            {
                "filename": r[0],
                "title": r[1],
                "content": r[2],
                "sha256": r[3],
                "citations": r[4],
                "unverified": r[5],
                "created_at": r[6],
            }
            for r in rows
        ]

    def list_articles(self, library_id):
        return {
            "items": [
                {
                    "filename": a["filename"],
                    "title": a["title"],
                    "sha256": a["sha256"],
                    "citations": a["citations"],
                    "unverified": a["unverified"],
                    "created_at": a["created_at"].isoformat(timespec="microseconds").replace("+00:00", "Z"),
                }
                for a in self.articles(library_id)
            ]
        }

    def read_article(self, library_id, filename):
        for article in self.articles(library_id):
            if article["filename"] == filename:
                return article["content"]
        raise Problem("wiki-not-found")

    def store_articles(self, library_id, verified):
        """Swap the library's article set in one transaction."""
        with self.repo.transaction(mutation=True) as conn:
            sources.require_library(conn, library_id, lock=True, active=True)
            conn.execute("DELETE FROM public.wiki_article WHERE library_id = %s", (library_id,))
            for name, record in verified.items():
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

    # -- citation verification (LL-F22) ------------------------------------
    def _catalog(self, library_id):
        return {r["source_id"]: r for r in sources.library_sources(self.repo, library_id)}

    def verify_citations(self, library_id, text):
        """Citations of an article, each verified against the library's stored originals by UUID."""
        catalog = self._catalog(library_id)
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
                    sources.load_source(self.repo, self.store, library_id, record["source_id"])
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
                "version": 1,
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
        base = {"source_id": str(source_id), "version": 1, "filename": row[2], "library_id": str(library_id)}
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
        if version is not None and version != 1:
            return {**failure, "error": "version_mismatch", "message": "the source is version 1"}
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
            self._collect_read(session, result)
            numbered = [f"{n}: {line}" for n, line in enumerate(result["text"].split("\n"), start)]
            result["text"] = "\n".join(numbered)
        return result

    def tool_resolve(self, session, body):
        """Read original lines while answering; a successful read is the session's read evidence."""
        result = self.resolve(session.library_id, body)
        if result["status"] == "resolved":
            self._collect_read(session, result)
            self._reads.setdefault(session.library_id, {}).setdefault(result["source_id"], []).append(
                (result["start_line"], result["end_line"])
            )
        return result

    def _collect_read(self, session, result):
        """Keep the canonical range actually returned by one successful read (run id bound later)."""
        if session.capture is not None:
            try:
                session.capture["reads"].append({"run_id": None, "source_ref": canonical(result)})
            except (KeyError, TypeError, ValueError):
                pass  # evidence that cannot be expressed canonically is not recorded

    def tool_search(self, session, body):
        if not isinstance(body, dict) or "query" not in body or set(body) - {"query", "top_k"}:
            raise Problem("invalid-input")
        query = body["query"]
        top_k = body.get("top_k", 5)
        if not nonempty_text(query) or len(query) > 500 or not is_int(top_k) or not 1 <= top_k <= 20:
            raise Problem("invalid-input")
        scoped = _TOOL_SESSION.set(session)
        try:
            return self.search(session.library_id, query.strip(), top_k)
        finally:
            _TOOL_SESSION.reset(scoped)

    def tool_write_wiki(self, session, filename, content):
        if not isinstance(filename, str) or not wiki.FILENAME.match(filename):
            raise Problem("invalid-input")
        if not isinstance(content, str) or len(content) > MAX_ARTICLE_BYTES:
            raise Problem("invalid-input")
        self._drafts[session.library_id]["articles"][filename] = content
        return {"saved": filename, "bytes": len(content.encode("utf-8"))}

    def tool_read_wiki(self, session, filename):
        draft = self._drafts[session.library_id]["articles"].get(filename)
        if draft is None:
            raise Problem("wiki-not-found")
        return draft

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

    def _rebuild_index(self, library_id):
        """Index the just-published Wiki; failures leave it not current and are reported, never raised."""
        if not self.settings.qmd_ready():
            return None, "runtime-unavailable"
        try:
            return qmd_adapter.build(self.settings, library_id, self.articles(library_id)), None
        except (qmd_adapter.QmdError, OSError):
            return None, "index build failed; the Wiki is committed and the index is not current"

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
            try:
                raw_hits = qmd_adapter.search(self.settings, library_id, query, top_k)
            except qmd_adapter.QmdError as exc:
                raise Problem("runtime-unavailable") from exc
            hits = []
            for raw in raw_hits:
                article = articles.get(raw["filename"])
                if article is None:
                    continue
                inside = [
                    c
                    for c in self.verify_citations(library_id, article["content"])
                    if raw["start_line"] <= c["wiki_line"] <= raw["end_line"]
                ]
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
            result = {"query": query, "engine": "qmd", "mode": "bm25", "hits": hits}
            # Captured before the lock opens: with the exact articles the hit mapping used.
            session = _TOOL_SESSION.get()
            capture = (
                None
                if self._capture_for(library_id) is None
                else self._capture_state(library_id, query, top_k, list(articles.values()), hits)
            )

        if session is not None:
            # A retrieval inside an Ask turn: no standalone observation; it joins that operation.
            if capture is not None:
                session.capture["retrievals"].append(capture)
            return result
        observation_id = self._publish_observation(self._search_observation(library_id, capture))
        if observation_id is not None:
            result["observation_id"] = observation_id
        return result

    def _capture_state(self, library_id, query, top_k, articles, hits):
        """Snapshot, retrieval and source bindings of one retrieval; ``None`` if not establishable."""
        try:
            snapshot = _snapshot_of(articles)
            source_ids = {ref["source_id"] for hit in hits for ref in hit["source_refs"]}
            return {
                "snapshot": snapshot,
                "retrieval": self._retrieval(None, query, top_k, snapshot, hits),
                "bindings": self._bindings(library_id, source_ids),
            }
        except (Problem, OSError, ValueError, qmd_adapter.QmdError):
            return None

    def _bindings(self, library_id, source_ids):
        """Canonical bindings of the cited sources (no document key: the service never sees one)."""
        if not source_ids:
            return {"state": "complete", "items": []}
        catalog = {row["source_id"]: row for row in sources.library_sources(self.repo, library_id)}
        items, complete = [], True
        for source_id in sorted(source_ids):
            row = catalog.get(source_id)
            if row is None:
                complete = False
                continue
            items.append(
                {
                    "library_id": str(library_id),
                    "source_id": source_id,
                    "version": 1,
                    "content_sha256": row["content_sha256"],
                    "document_key": None,
                    "line_count": row["line_count"],
                    "verification": "verified",
                }
            )
        return {"state": "complete" if complete else "partial", "items": items}

    def _search_observation(self, library_id, capture):
        """One direct search observation, or ``None`` when its state could not be established."""
        if capture is None:
            return None
        library_id = str(library_id)
        retrieval = capture["retrieval"]
        return {
            "schema_version": 1,
            "artifact_type": "observation",
            "artifact_id": str(uuid4()),
            "library_id": library_id,
            "product_revision": None,
            "revision_provenance": "unknown",
            "observed_at": _utc_now(),
            "subject_kind": "search",
            "subject_id": uuid4().hex,
            "dataset": None,
            "case_id": None,
            "operation_id": None,
            "operation_record": None,
            "disposition": "completed",
            "source_bindings": capture["bindings"],
            "snapshots": {"state": "complete", "items": [capture["snapshot"]]},
            "published_snapshot_sha256": None,
            "retrievals": {"state": "complete", "items": [retrieval]},
            "reads": {"state": "complete", "items": []},
            "attempted_references": {"state": "complete", "items": []},
            "answer": None,
            "limitations": [],
            "source_inspections": {"state": "unavailable", "items": None},
        }

    @staticmethod
    def _retrieval(run_id, query, top_k, snapshot, hits):
        """One actual retrieval: the ranking and the snapshot it was mapped against.

        A ranked unit is known only through the exact article bytes: its id carries the snapshot
        digest, the filename, the article content digest and the inclusive line range, so the same
        filename and range over changed bytes is a different unit.
        """
        digests = {article["filename"]: article["content_sha256"] for article in snapshot["articles"]}
        return {
            "run_id": run_id,
            "query": query,
            "top_k": top_k,
            "snapshot_sha256": snapshot["snapshot_sha256"],
            "hits": {
                "state": "complete",
                "items": [
                    {
                        "unit_id": ":".join(
                            (
                                snapshot["snapshot_sha256"],
                                h["document"]["filename"],
                                digests.get(h["document"]["filename"]) or "unknown",
                                str(h["document"]["start_line"]),
                                str(h["document"]["end_line"]),
                            )
                        ),
                        "original_rank": h["original_rank"],
                        "score": h["score"],
                        "filename": h["document"]["filename"],
                        "start_line": h["document"]["start_line"],
                        "end_line": h["document"]["end_line"],
                        "mapping_status": h["mapping_status"],
                        "source_refs": h["source_refs"],
                    }
                    for h in hits
                ],
            },
        }

    def _captured_bindings(self, library_id, source_ids):
        """Bindings, or an explicit unavailable collection when they cannot be established."""
        try:
            return self._bindings(library_id, source_ids)
        except (Problem, OSError, ValueError):
            return {"state": "unavailable", "items": None}

    def _publish_observation(self, observation):
        """Publish one operation-bound observation (id = operation id); never raises."""
        capture = self._capture_for(observation["library_id"]) if observation is not None else None
        if capture is None:
            return None  # nothing to publish, or capture does not cover this library
        try:
            capture_adapter.write_observation(capture["capture_root"], observation)
        except (ValueError, OSError):
            return None  # a capture failure is distinct from the public result
        return observation["artifact_id"]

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
        operation = session.operation
        snapshot = None
        try:
            try:
                snapshot = self._generate(session, report)
            finally:
                self._release(session)
            report["duration_s"] = round(time.time() - started, 2)
            self._publish_operation(operation, "complete" if report["published"] else "incomplete", report)
        except Problem as exc:
            self._fail_operation(operation, exc)
            raise
        except BaseException:
            self._fail_operation(operation, None)
            raise
        self._keep(library_id, "generate", report)
        if snapshot is not None:
            # The Wiki as committed at the publication boundary; its operation record now exists.
            self._publish_observation(
                self._operation_observation(
                    operation,
                    "wiki",
                    "completed",
                    record=operation.record_ref,
                    snapshots=[snapshot["snapshot"]],
                    published=snapshot["snapshot"]["snapshot_sha256"],
                    bindings=snapshot["bindings"],
                )
            )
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
        known = self._catalog(session.library_id)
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
        """Run plan and articles and publish once; return the published Wiki snapshot when captured."""
        try:
            planned = self._plan(session, report)
        except PlanInvalid as exc:
            report["failure_reason"] = str(exc)
            return None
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
            return None  # the previous Wiki and its index stay untouched
        snapshot = None
        with self._index_lock:  # publication and the rebuild of its index are one serialized step
            self.store_articles(session.library_id, verified)
            if self._capture_for(session.library_id):
                # Incomplete candidate content is not a snapshot: read back what was committed and
                # cite the sources its verified citations actually name.
                def committed():
                    articles = self.articles(session.library_id)
                    cited = {
                        c["source_id"]
                        for article in articles
                        for c in self.verify_citations(session.library_id, article["content"])
                        if c["status"] == "verified"
                    }
                    return {
                        "snapshot": _snapshot_of(articles),
                        "bindings": self._bindings(session.library_id, cited),
                    }

                snapshot = self._captured(session, committed)
            index, error = self._rebuild_index(session.library_id)
        if index is not None:
            report["index"] = index
        else:
            report["index_error"] = error
        report.update(status="complete", published=True)
        return snapshot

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
    def ask(self, library_id, question):
        self.require_library(library_id, active=True)
        sources.require_store(self.store)
        self.require_model()
        self.require_qmd()
        with self._index_lock:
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
            return self._answer(session, library_id, question, started)
        except Problem as exc:
            self._fail_operation(session.operation, exc)
            self._publish_failed(session, "failed")
            raise
        except BaseException:
            self._fail_operation(session.operation, None)
            self._publish_failed(session, "unknown")
            raise

    def _answer(self, session, library_id, question, started):
        """The admitted Ask: one model turn, grounding, record and observation."""
        published = self._captured(session, lambda: _snapshot_of(self.articles(library_id)))
        try:
            trace = self._run(session, wiki.ASK_PROMPT.format(question=question), "ask")
        finally:
            reads = self._reads.pop(session.library_id, {})
            self._release(session)
        answer, references = self._split_refs(trace["text"])
        status, grounded = "failed", []
        run_ok = trace["ok"] and trace["finish_reason"] != "length"
        # Model-attempted references stay private and separate from the final public ones.
        attempted = {"state": "complete", "items": []} if run_ok else {"state": "unavailable", "items": None}
        if run_ok:
            # Each reported reference is verified again, independently of the model text, and must be
            # wholly covered by original ranges this session actually read.
            status = "grounded"
            for ref in references:
                try:
                    result = self.resolve(library_id, ref)
                except Problem:  # schema-invalid reference: no evidence
                    result = None
                attempted["items"].append(
                    {
                        "reference": canonical(result) if _resolved(result) else None,
                        "verification": "verified" if _resolved(result) else "invalid",
                    }
                )
                if not _resolved(result) or not covered(
                    reads.get(result["source_id"], []), result["start_line"], result["end_line"]
                ):
                    status = "insufficient_evidence"
                    break
                grounded.append(canonical(result))
            if len(attempted["items"]) < len(references):
                attempted["state"] = "partial"  # references after the failing one were not judged
            if not answer or not grounded:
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
        self._publish_operation(session.operation, status, result)
        self._keep(library_id, "ask", result)
        if session.capture is not None:
            captured = session.capture
            snapshots = [entry["snapshot"] for entry in captured["retrievals"]]
            if published is not None:
                snapshots.append(published)
            self._publish_observation(
                self._operation_observation(
                    session.operation,
                    "ask",
                    "completed" if run_ok else "failed",
                    record=session.operation.record_ref,
                    retrievals=[entry["retrieval"] for entry in captured["retrievals"]],
                    snapshots=snapshots,
                    published=published["snapshot_sha256"] if published is not None else None,
                    reads=list(captured["reads"]),
                    attempted=attempted,
                    answer={
                        "question": question,
                        "text": answer,
                        "grounding_status": status,
                        "final_references": {"state": "complete", "items": grounded},
                    },
                )
            )
        return result

    def _publish_failed(self, session, disposition):
        """An admitted Ask that raised: the evidence gathered so far, and no served answer."""
        if session.capture is not None:
            self._publish_observation(self._failed_observation(session, disposition))

    def _failed_observation(self, session, disposition):
        captured = session.capture
        return self._operation_observation(
            session.operation,
            "ask",
            disposition,
            record=session.operation.record_ref,
            retrievals=[entry["retrieval"] for entry in captured["retrievals"]],
            snapshots=[entry["snapshot"] for entry in captured["retrievals"]],
            reads=list(captured["reads"]),
            attempted={"state": "unavailable", "items": None},
        )

    def _captured(self, session, build):
        """Build capture state for an admitted session; an obstruction yields ``None``, never an error."""
        if session.capture is None:
            return None
        try:
            return build()
        except (Problem, OSError, ValueError, qmd_adapter.QmdError):
            return None

    def _fail_operation(self, operation, problem):
        """Finalize an admitted operation that ended in an exception.

        A known Problem is ``failed``, except commit-outcome-unknown and anything unexpected, which
        are ``unknown``. An admitted Problem carries the operation correlation pair.
        """
        unknown = problem is None or problem.kind == "commit-outcome-unknown"
        outcome, kind = ("unknown", None) if unknown else ("failed", problem.kind)
        self._publish_operation(operation, outcome, problem, problem_type=kind)

    def _operation_observation(
        self,
        operation,
        subject_kind,
        disposition,
        *,
        record=None,
        snapshots=(),
        published=None,
        retrievals=(),
        reads=(),
        attempted=None,
        answer=None,
        bindings=None,
    ):
        """The observation of one admitted Generate/Ask operation: its id is the operation id.

        Tool evidence is bound to the run of its turn. Collections the operation did not produce are
        complete and empty; an unpublished operation record is a null reference, never an invented one.
        """
        run_id = operation.turns[-1]["run_id"] if operation.turns else None
        for item in reads:
            item["run_id"] = run_id
        retrievals = [{**item, "run_id": run_id} for item in retrievals]
        if bindings is None:
            # Every source this operation actually touched: read, retrieved, attempted or finally cited.
            touched = {read["source_ref"]["source_id"] for read in reads}
            touched |= {
                ref["source_id"]
                for item in retrievals
                for hit in item["hits"]["items"]
                for ref in hit["source_refs"]
            }
            if attempted and attempted["items"]:
                touched |= {
                    item["reference"]["source_id"] for item in attempted["items"] if item["reference"]
                }
            if answer:
                touched |= {ref["source_id"] for ref in answer["final_references"]["items"]}
            bindings = self._captured_bindings(operation.library_id, touched)
        return {
            "schema_version": 1,
            "artifact_type": "observation",
            "artifact_id": operation.operation_id,
            "library_id": operation.library_id,
            "product_revision": None,
            "revision_provenance": "unknown",
            "observed_at": _utc_now(),
            "subject_kind": subject_kind,
            "subject_id": operation.operation_id,
            "dataset": None,
            "case_id": None,
            "operation_id": operation.operation_id,
            "operation_record": record,
            "disposition": disposition,
            "source_bindings": bindings,
            "snapshots": {"state": "complete", "items": _distinct(snapshots)},
            "published_snapshot_sha256": published,
            "retrievals": {"state": "complete", "items": retrievals},
            "reads": {"state": "complete", "items": list(reads)},
            "attempted_references": attempted or {"state": "complete", "items": []},
            "answer": answer,
            "limitations": [],
            "source_inspections": {"state": "unavailable", "items": None},
        }

    def _publish_operation(self, operation, outcome, payload, *, problem_type=None):
        """Finalize the immutable operation record and correlate it in the public response.

        An evidence write failure changes only ``evidence_status``; it never changes the original
        result and never masks the original exception. The reference of the record that was
        published stays on the operation for the observation that cites it.
        """
        status, record = "unavailable", None
        try:
            # The evidence root is service-owned. Creating it is best-effort: an operator-owned
            # obstruction (a file where the root belongs) must never fail or undo the public result.
            base = self.settings.runtime_dir / "evidence"
            base.mkdir(exist_ok=True)
            root = base / "v1"  # the operation writer publishes under <root>/<library>/<operation>
            root.mkdir(exist_ok=True)
            urn = f"urn:lorelibrary:problem:{problem_type}" if problem_type else None
            target = evidence.write_operation(root, operation.finalize(outcome, urn))
            raw = target.read_bytes()
            status = "available"
            record = {
                "artifact_id": operation.operation_id,
                "path": f"v1/{operation.library_id}/{operation.operation_id}.json",
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        except (ValueError, OSError):
            status = "unavailable"
        capture = self._capture_for(operation.library_id)
        if record is not None and capture is not None:
            # The same bytes under the private capture root, where a run can verify what it cites.
            try:
                path = capture_adapter.write_operation_copy(
                    capture["capture_root"], operation.library_id, operation.operation_id, raw
                )
                record = {**record, "path": path}
            except (ValueError, OSError):
                record = None  # never cite a record the run cannot verify
        if isinstance(payload, dict):  # a public result
            payload["operation_id"] = operation.operation_id
            payload["evidence_status"] = status
        elif isinstance(payload, Problem):
            payload.operation_id = operation.operation_id
            payload.evidence_status = status
        operation.record_ref = record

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
