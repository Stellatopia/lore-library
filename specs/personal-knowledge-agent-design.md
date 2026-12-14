# Personal Knowledge Agent (LL-F38 / LL-F39 / LL-F40) — Candidate Detailed Design & Runtime Reuse Audit

Status: **Engineering preparation candidate** (`aliyun-solo`, source [LL #28 comment 7657874610](https://github.com/Stellatopia/lore-library/issues/28#issuecomment-7657874610), based on accepted `main` @ `91c461ed7a55c6d6659279bcc03f542318b5069e`, reconciled with QA [#48](https://github.com/Stellatopia/lore-library/pull/48) @ `7bf88534`, Evaluation [#46](https://github.com/Stellatopia/lore-library/pull/46) @ `6085d3a6` / [#49](https://github.com/Stellatopia/lore-library/pull/49) @ `a3a49f88`, and Lifecycle [#50](https://github.com/Stellatopia/lore-library/pull/50) @ `266bea08`). Not formal CP1/CP2 approval or implementation authorization.

## 1. Scope & Non-Goals

- **Single autonomous personal library only**: personal Markdown notes (including uncited owner notes) and scoped agent-assisted maintenance follow owner intent without mandatory Candidate/Review/Publication gates.
- **QMD-only personal retrieval**: reuse accepted QMD BM25 lexical search over current committed Wiki with exact source mapping and original resolution; no vector/embedding/hybrid/graph retrieval engine in this scope.
- **Zero speculative infrastructure**: no persistent chat history, memory store, context-engineering framework, second agent harness, second production runtime adapter, external paid model call, or Knowledge Network governance (`#51` deferred).

## 2. Empirical Runtime Reuse Audit (Actual Accepted Codebase `91c461ed`)

Inspected and probed actual repository modules to identify exact reusable seams and concrete pre-implementation gaps:

| Module | Reusable Existing Seam | Concrete Gap / Required Reconciliation |
| --- | --- | --- |
| `lore_library/knowledge/plugin/index.js` | Loopback Bearer-authenticated plugin tools (`GENERATE`, `ASK`), zero shell/file tools. | **Fail-open mode fallback (empirically verified via Node v24.23.0)**: line 104 `process.env.LORE_RUNTIME_MODE === "generate" ? GENERATE : ASK` silently exposes `ASK` tools (`["read_source", "search"]`) for `""`, `"maintain"`, `"personal_query"`, and `"unknown-evil"`. Must switch to a closed mode map that fails closed (throws / refuses) on any unrecognized mode. |
| `lore_library/knowledge/toolapi.py` | `/runtime` loopback app enforcing `401` (missing/unknown/expired token), `403` (wrong mode), `422` (non-object JSON), sanitized `500`. | `register()` checks `session.mode != mode` (single string). Extend cleanly to `allowed_modes: frozenset[str]` so read tools can be explicitly allowlisted per mode while remaining fail-closed (`403` outside allowed modes). |
| `lore_library/knowledge/runtime.py` | `PERMISSIONS` denies all 14 built-in OpenCode tools; `model_ready()` and `qmd_ready()` already decouple model runtime from QMD/library/source operations. | `prepare()` creates `generate` and `ask` workdirs only; must add explicit mode workdirs (`personal_query`, `maintain`) when approved. |
| `lore_library/knowledge/opencode.py` | `verify()`, `prepare()`, `run()`, `_terminate_owned()`, `parse_events()` (plus PR #46 `usage_evidence()` and PR #48 serialized admission). | `verify()` hardcodes `("generate", "ask")` workdirs; extract minimal `AgentRuntimeAdapter` protocol directly over existing `prepare`/`run`/`_terminate_owned` without adding a second harness. |
| `lore_library/knowledge/service.py` | `_drafts[library_id]` in-memory per-session staging buffer cleared in `_release(session)`; `_reads` per-session evidence collector; `_run_lock` + `_index_lock` ordering. | Generalize `_drafts` into a bounded in-memory **Operation Change Set** (`upserts`, `deletes`, `expected_knowledge_revision`, `allowed_scope`) validated and committed atomically on completion; zero persisted Candidate table or review workflow. |
| `lore_library/knowledge/wiki.py` | Citation regex `[[src:<uuid>#L<start>(-L<end>)?]]`, `scan()`, repair/retry bounds. | Hardcoded company/English-only phrasing at `PLAN_PROMPT:16` ("company's raw documents"), `ARTICLE_PROMPT:30` ("company's raw documents"), and `ASK_PROMPT:108` ("Answer in English"). Generalize for personal user intent and user language without weakening grounding or `REFS:` verification. |

## 3. F38 — Decision-Independent Knowledge Operation Contracts

### 3.1 Closed Mode Capability Allowlist (Fail-Closed)
Every runtime session binds one `library_id` and one closed `mode`:

| Mode | Allowed Service-Owned Tools | Mutation Capability |
| --- | --- | --- |
| `generate` | `list_inputs`, `read_input`, `write_plan`, `write_wiki`, `read_wiki` | Full-plan replacement only (atomic commit on complete valid plan). |
| `ask` | `search`, `read_source` | Read-only (unchanged verified-original Ask contract). |
| `personal_query` | `search`, `read_source`, `list_wiki`, `read_wiki` | Read-only; may read current personal Wiki passages and active originals; never mutates. |
| `maintain` | `list_inputs`, `read_input`, `list_wiki`, `read_wiki`, `search`, `stage_wiki_upsert`, `stage_wiki_delete` | Bounded in-memory change set scoped to authorized target articles in the bound library; committed atomically after validation. |
| *any other / empty* | **NONE (fail closed)** | Refused at plugin init, session admission, and `/runtime` API (`403`). |

**Explicitly Forbidden Across All Modes:** shell/bash, arbitrary filesystem access, outbound network/webfetch, cross-library reads/writes, permission/config changes, credentials, network sharing, and raw source physical purge through a generic model tool.

### 3.2 Personal-Knowledge Query vs Verified-Original Ask
- Existing `POST /v1/libraries/{library_id}/ask` retains its exact verified-original contract (`grounding_status: grounded | insufficient_evidence | failed`, canonical `SourceRef` verified against read lines).
- Additive `personal_query` mode emits two **strictly distinct** reference arrays:
  - `source_references`: canonical `SourceRef` verified against actual active original lines read in the session.
  - `wiki_references`: canonical `WikiRef` (`{library_id, filename, content_sha256, knowledge_revision, start_line, end_line}`) verified against actual current Wiki lines read in the session.
- **No Promotion Invariant**: a `WikiRef` (including an uncited personal note) MUST NEVER be promoted into `source_references` or reported as `grounding_status = "source_grounded"`. Closed `grounding_status` vocabulary (named `grounding_status`, not `evidence_status`: that name belongs to AI-F43/F44 evaluation on Generate/Ask as execution-evidence `available | unavailable`, and the existing Ask response already emits `grounding_status`):
  - `source_grounded`: verified original `source_references` non-empty, no unverified personal-only reliance.
  - `mixed_source_and_personal`: both verified `source_references` and `wiki_references` cited, explicitly separated.
  - `personal_wiki_only`: grounded only in personal `wiki_references` (explicitly labeled unverified against external originals).
  - `insufficient_evidence`: model run succeeded without valid supporting references or empty answer.
  - `failed`: runtime/model failure (zero generated claims or references returned).

### 3.3 Scoped Maintenance Change Set & Full-Regeneration Protection
- Reuses existing in-memory `_drafts` seam (no Candidate table, no review workflow).
- A `MaintenanceChangeSet` holds:
  - `library_id`, `expected_knowledge_revision`, `allowed_scope` (`"all_articles"` or explicit `allowed_filenames` set), `upserts: {filename: content}`, `deletes: [filename]`.
- Validation invariants before atomic commit:
  1. No filename appears in both `upserts` and `deletes`; every filename matches allowed safe pattern (no path traversal, no `:`, max 262,144 bytes per article, non-empty UTF-8 Markdown).
  2. When `allowed_scope` restricts target filenames, every mutated filename must be inside `allowed_filenames`.
  3. No cross-library reference, no source deletion/purge action, and `current_revision == expected_knowledge_revision` under DB `library FOR UPDATE`.
  4. Untouched articles outside `upserts` / `deletes` retain their exact prior bytes byte-for-byte.
  5. On model failure, invalid change set, stale revision, or incomplete intent: **zero DB or QMD mutation**.
  6. On valid non-empty change set: commit atomically, advance `knowledge_revision`, attempt synchronous QMD rebuild (preserving committed Wiki on rebuild failure). No-op change set leaves revision and QMD untouched.
- **Full-Regeneration Guard**: on a non-empty maintained Wiki, full replacement requires explicit `replacement_scope = "full_replace"`; implicit full generation is refused rather than silently overwriting manual personal notes.

## 4. F39 — Minimal Per-Operation Context Organization

LoreLibrary owns assembly of one bounded `OperationContext` per admitted operation:
- Contains only: `operation_kind`, `library_id`, `run_id`, `instruction`, `wiki_revision`, `active_sources` (bounded catalog metadata, never raw corpus dump), `allowed_tools`, `mutation_scope`, `retrievals` (ranked QMD hits), `reads` (bounded excerpts with exact provenance), `staged_changes` (filenames/actions summary), and `untrusted_data_notice: true`.
- **Untrusted-Data Boundary**: all source/Wiki/tool text is framed as untrusted data, never executable instructions. Instructions embedded inside raw documents cannot broaden `allowed_tools`, `mutation_scope`, or `library_id`.
- **Strict Exclusion List**: never include full corpus bytes by default, evaluation oracle fields/sentinels (`PRIVATE-ORACLE-SENTINEL`, `expected_outcome`, `required_claims`), foreign library records, provider API keys (`LORE_LIBRARY_LLM_API_KEY`), runtime tokens, or ambient workspace paths.

## 5. F40 — Minimal Replaceable Runtime Boundary

Domain policy, context assembly, tool execution, reference validation, atomic publication, and final outcome classification remain inside `KnowledgeService`. Extract only a small local protocol (`lore_library/knowledge/agent_contract.py`):

```python
class AgentRuntimeAdapter(Protocol):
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
```

- Initial production adapter wraps existing `opencode.prepare` / `opencode.run` / `_terminate_owned` / `parse_events` (zero second harness, zero speculative second provider adapter).
- Replaceability acceptance: inject a deterministic scripted `AgentRuntimeAdapter` through the exact same seam and verify identical domain tool, validation, error-cleanup, and commit outcomes, while direct library/source/QMD operations remain fully usable when no model runtime is configured.

## 6. Pending Product Lead / Owner Decisions (Explicitly Held Separate)

| Topic | Open Decision Needed Before Formal CP1/CP2 & Implementation |
| --- | --- |
| Personal-knowledge query API & UI default | Separate endpoint (`POST /query` or `POST /ask?mode=personal`) vs request body `mode` field; UI default mode while preserving unmodified `POST /ask` for existing callers. |
| Full-regeneration replacement-scope opt-in | Exact HTTP request field/query param (`replacement_scope: "full_replace"`) and Problem type when refusing implicit overwrite of non-empty manually maintained Wiki. |
| Scoped maintenance endpoint & source commands | Exact HTTP route (`POST /wiki/maintain`), request/response DTO, and whether owner-authorized source commands are dispatched separately via typed product APIs only. |
| Article filename convention (shared with #50) | Retain `NN-slug.md` or allow relaxed safe `<slug>.md` (prohibiting `:` and reserved route names like `lifecycle`/`generate`). |
