# Proactive Knowledge Maintenance (LL-F25) — Candidate Deterministic Signal & Optional Maintenance Design

Status: **Engineering preparation candidate** (`aliyun-solo`, source [LL #15 comments 7657909472 / 7657945272](https://github.com/Stellatopia/lore-library/issues/15#issuecomment-7657945272), based on accepted `main` @ `91c461ed7a55c6d6659279bcc03f542318b5069e`, aligned with PR #50 @ `266bea08` and LL #28 F38–F40 @ `7657874610`). Not formal CP1/CP2 approval or implementation authorization.

## 1. Scope, Autonomy & Hard Non-Goals

- **Optional, owner-directed personal library extension**: operates strictly on explicit invocation (owner health check, lightweight deterministic freshness signal on source/Wiki operations, or explicit owner-directed maintenance instruction).
- **QMD-only personal retrieval**: reuses existing QMD BM25 lexical index and `wiki.scan()` / `verify_citations()` mechanical verification; no vector/hybrid/graph engine.
- **Hard Non-Goals**:
  - No background scheduler, cron, periodic polling daemon, or automatic paid LLM run on source upload/edit/removal.
  - No mandatory Candidate table, Review workflow, Publication approval, evidence packet, global Claim database, numeric confidence score, or automatic truth/falsity verdict.
  - No compulsory question logging or mandatory evaluation before maintenance; optional reuse of `#46`/`#49` observations only when already enabled.
  - No AIComposeKit or Knowledge Network governance (`#51`) dependency.

## 2. Deterministic Signal Contract (Zero Model Calls)

Deterministic signals are computed solely from authoritative local state (committed `raw_source` + lifecycle states `current`/`superseded`/`removed`, current committed `wiki_article` text and exact `[[src:<uuid>#L<start>(-L<end>)?]]` citations, optional source context `effective_until`, corpus/knowledge revisions, and QMD index currentness). No new database finding table is required; signals are returned in a bounded response object (`HealthCheckReport`).

| Signal Kind (`finding_kind`) | Deterministic Condition | Honest Limitation / Non-Claim Invariant |
| --- | --- | --- |
| `stale_reference_superseded` | Current Wiki cites a `source_id` whose lifecycle status is `superseded`. | Reports exact `filename`, `wiki_line`, `source_id`, and `successor_source_id`; does NOT assert the article's prose is factually false or auto-delete the article. |
| `broken_reference_removed` | Current Wiki cites a `source_id` whose lifecycle status is `removed`. | Reports exact locator; preserves owner's derived text by default; never treats removed source as verified evidence. |
| `broken_reference_invalid_range` | Current Wiki cites an unknown `source_id` or line range outside `1..line_count` / inverted. | Mechanical locator check only; never fabricates corrected line numbers. |
| `unreferenced_current_source` | A `current` source (including a newly added or replacement edition) has zero citations in the current Wiki. | Explicitly labeled `unreferenced`, **NOT** proven uncovered facts; personal library has no universal obligation to incorporate every source. |
| `declared_expiry_reached` | A `current` source declares `effective_until` (ISO date `YYYY-MM-DD`) strictly before `as_of`. | Explicitly labeled `declared_expiry`, **NOT** factual falsity. Missing `effective_until` (`null`) is unknown and emits zero signal. |
| `index_noncurrent` | Current Wiki is non-empty and QMD index reports `current == False`. | Recommends model-free `POST /index` rebuild; zero LLM invocation required. |

### Honest Non-Signal & Uncertainty Invariants
1. **Uncited personal notes are valid**: a Markdown Wiki article with zero `[[src:...]]` citations emits ZERO broken/stale citation signals.
2. **Search/runtime failure is never a knowledge gap**: `urn:lorelibrary:problem:runtime-unavailable`, `index-missing`, `persistence-unavailable`, and `runtime-busy` represent operational unavailability, NEVER `knowledge_gap` or missing-fact findings.
3. **Conflicting descriptions**: semantic duplication, gaps, or conflicting assertions require explicit owner-selected content and optional model inspection; conflicting descriptions preserve scope/uncertainty unless the owner explicitly directs a justified edit. Never invent raw source bytes to fill a missing fact.

## 3. Optional Maintenance Flow (Reusing F38–F40 `MaintenanceChangeSet`)

- **`inspect_only` mode**: computes deterministic signals (and optional explicitly authorized semantic findings when requested), returns bounded `HealthCheckReport` with concrete locators, observed revisions, limitations, and proposed actions; **never mutates Wiki, sources, or QMD index**.
- **`apply` mode** (only on explicit owner-directed instruction):
  - Captures current `knowledge_revision` and reuses F38–F40's bounded in-memory `MaintenanceChangeSet` seam (zero Candidate table or review gate).
  - Modifies only explicitly targeted articles inside authorized scope, preserving unrelated articles and uncited personal notes byte-for-byte.
  - On actual committed content change: advances `knowledge_revision` and invokes synchronous QMD rebuild (`rebuild_required = True`); if QMD rebuild fails, retains committed Wiki and surfaces `index_noncurrent` for model-free recovery.
  - **No-op idempotence**: if resulting article bytes equal existing committed bytes, makes zero DB revision bump and sets `rebuild_required = False` (does not repeatedly rebuild or loop merely because an advisory signal persists).
  - **Fail-closed on unsafe/stale state**: stale `expected_knowledge_revision`, out-of-scope filename, cross-library reference, generic `purge_source` attempt, partial/invalid change set, or runtime failure commits ZERO mutation and leaves unrelated library operations available.

## 4. Empirical Codebase Reuse Verification (`main` @ `91c461ed`)

Verified directly against disposable PG 16.15 + real QMD 2.9.0 (`model=False`, zero model calls):
- `lore_library/knowledge/wiki.py::scan()` already extracts exact `(wiki_line, citation, source_id, start_line, end_line)` tuples deterministically in pure Python.
- `KnowledgeService.verify_citations()` already detects `source_not_found`, `invalid_line_range`, `line_range_out_of_bounds`, `range_too_large`, and `content_hash_mismatch` without touching any model runtime.
- `GET /v1/libraries/{library_id}/index` already reports `current: False` cleanly when QMD is out of sync or unbuilt (`model=False`).

## 5. Pending Product Lead / Owner Decisions (Explicitly Held Separate)

| Topic | Open Decision Needed Before Formal CP1/CP2 & Implementation |
| --- | --- |
| Health-check & inspect API surface | Dedicated read-only endpoint (`GET /v1/libraries/{library_id}/wiki/health` or `POST /wiki/maintain/inspect`) vs inline advisory summary on `GET /wiki/lifecycle`. |
| Optional semantic LLM health check | Exact explicit opt-in flag, target article/source subset limit, and output structure when owner explicitly requests model-assisted conflict/gap inspection. |
| Optional `#46`/`#49` observation reuse | Whether health checks may optionally read operator-provided local observation files (never required; personal library works with zero evaluation artifacts). |
| Dependent prerequisites | Full live `stale_reference_superseded` / `broken_reference_removed` / `declared_expiry_reached` depend on LL #50 lifecycle states; owner-directed `apply` depends on LL #28 F38–F40 `MaintenanceChangeSet`. |
