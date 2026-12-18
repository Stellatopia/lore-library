# Personal Knowledge Lifecycle — Design Reconciliation & Migration Blueprint

Status: **Engineering preparation candidate** (`aliyun-solo`, based on [PR #50](https://github.com/Stellatopia/lore-library/pull/50) @ `266bea087db0b414d960b73d60a32cd11cd7edfe`, accepted `main` @ `91c461ed7a55c6d6659279bcc03f542318b5069e`, and QA [#48](https://github.com/Stellatopia/lore-library/pull/48) @ `7bf88534f954e299e05291cde8552f6517b240a9`). Not formal CP1/CP2 approval or implementation authorization.

## 1. Agreed Slices vs Pending Decisions

### Agreed Slices (Owner-Confirmed Functional Direction, PR #50 #7657825106)
1. **Immutable Source Edition Identity & Explicit Replacement (`LL-F21` / `LL-F22`)**:
   - Independent `POST /sources` retains existing contract (`version = 1`, `predecessor_source_id = null`, same filename/bytes allowed).
   - Explicit `POST /sources/{source_id}/versions` with strong `If-Match` creates a new UUID, `version = predecessor.version + 1`, immutable original bytes in `<source_root>/<library_id>/<new_source_id>`, and marks predecessor `superseded` (single successor enforced).
   - Ordinary `GET /sources` and model `list_inputs` expose only `status = 'current'` editions. Retained `superseded` editions remain addressable by exact UUID, actual positive `version`, and exact `sha256` via `GET /sources/{id}`, `/content`, and `POST /sources/resolve`; an old reference never redirects to newer bytes.
2. **Owner-Directed Local Logical Removal (Agreed Core)**:
   - `DELETE /sources/{source_id}` with strong `If-Match` marks the edition `removed` with no mandatory approval or retention period, excludes it from active listing and model inputs, refuses `POST /sources/resolve` with `status = "failed"` and no original text, and retains derived Wiki articles without blocking the library or triggering automatic paid model calls.
   - Search mapping and grounded Ask never award verified `SourceRef` credit to a `removed` source.
3. **Current Knowledge State, Optimistic Revision & Direct Wiki Mutation**:
   - Track `corpus_revision`, `knowledge_revision`, `generation_corpus_revision`, and canonical `manifest_sha256` per library (`GET /wiki/lifecycle`, strong `ETag`).
   - Direct `PUT /wiki/{filename}` and `DELETE /wiki/{filename}` with strong `If-Match` mutate the current Wiki atomically without Candidate/Review gates or compulsory full history tables. Byte-identical `PUT` is a no-op that preserves `knowledge_revision` and skips QMD rebuild.
   - Legacy existing Wiki rows migrate with `generation_corpus_revision = NULL` (`freshness = "unknown"`), never fabricating history.
4. **QMD-Only Synchronous Index Consistency**:
   - Personal library retrieval remains QMD-only (BM25 over current committed Wiki).
   - Index currentness verifies exact collection filename set equality against `qmd ls`, exact materialized file digests under the library wiki directory, and canonical `manifest_sha256` (identical formula to PR #49's snapshot digest) — not file count alone.
   - Actual committed Wiki mutations attempt synchronous QMD rebuild under `_index_lock`; failed rebuild preserves committed Wiki and marks index noncurrent (`POST /index` recovers without model); original-only changes and no-op edits skip QMD content rebuild.

### Pending Owner / Product Lead Decisions (Explicitly Held Separate)
| Topic | Open Decision Needed Before Protected Baseline / Implementation |
| --- | --- |
| Physical byte deletion & recovery | Exact opt-in API shape (query parameter vs dedicated purge operation), durable `storage_state` (`retained` / `purge_pending` / `purged`) retry/reconciliation protocol when `unlink` fails after commit, and exact Problem/response taxonomy. Logical removal must never be advertised as erasure. |
| Display rename | Exact endpoint (`PATCH /sources/{id}` vs `/lifecycle`), whether `raw_source.filename` remains immutable with `raw_source_lifecycle.display_filename` override, and whether `SourceRef.filename` emits current display name or original ingest filename. |
| Direct Markdown article naming & uncited notes | Current `0003_wiki_article.sql` and `knowledge_api.py` enforce `^[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*\.md$`. Confirm whether owner-created articles keep `NN-slug.md` or relax to safe `<slug>.md` (still prohibiting `:` to preserve PR #49 `unit_id` grammar). Confirm explicit DTO distinction for uncited personal notes vs verified AI articles and multi-article merge/split atomic change-set endpoint (coordinated with F38–F40). |
| Separate personal-note Ask mode | Explicitly separate decision from existing verified-original Ask (`ASK-01/02`); must not weaken existing grounding guarantees. |
| Optional source context metadata | Exact DTO and update endpoint for optional descriptive fields (`effective_from`, `effective_until`, `applicability`, `provenance`). |
| Historical source listing | Exact query/endpoint for listing retained `superseded` / `removed` editions (ordinary `GET /sources` returns `current` only). |

## 2. Exact Codebase Gaps Reconciled Against Accepted Main (`91c461ed`) & QA (`7bf88534`)

1. **Applied Migration Constraint (`lore_library/migrations/0002_raw_source.sql:6`)**:
   - Current table enforces `version integer NOT NULL DEFAULT 1 CHECK (version = 1)`.
   - `lore_library/repository.py:130-177` (`check_ready`) enforces exact column sets and exact `{"SELECT", "INSERT"}` privileges on `raw_source`.
   - **Resolution**: Never edit `0002_raw_source.sql`. Introduce additive migration `0004_personal_lifecycle.sql` (blueprint below) after CP1/CP2 approval, updating `raw_source` version check to `CHECK (version >= 1)` while preserving `raw_source` `SELECT, INSERT`-only runtime privileges and adding separate mutable tables `raw_source_lifecycle` and `library_knowledge_state`.
2. **Hardcoded `version = 1` in Resolution & Citations (`lore_library/knowledge/service.py:249, 285, 300`, `lore_library/sources.py:113, 169`)**:
   - `verify_citations()` and `resolve()` currently hardcode `"version": 1` and reject `version != 1`.
   - `sources.library_sources()` does not select `version` or filter by lifecycle `status = 'current'`.
   - **Resolution**: Select actual `raw_source.version` and join `raw_source_lifecycle`; enforce `version == row.version` on `resolve()`, filter `list_sources`/`library_sources` to `status = 'current'`, and refuse `status = 'removed'` on `resolve()` / `/content` without reading or returning original bytes.
3. **Count-Only QMD Index Currentness Check (`lore_library/knowledge/qmd.py:124`)**:
   - Current check: `current = bool(articles) and manifest == now and len(files) == len(articles)`.
   - If the QMD collection contains a different filename of equal count (or materialized disk bytes drift from `now`), count equality alone falsely reports `current = True`!
   - **Resolution**: Compare exact filename set `{uri.removeprefix(f"qmd://{name}/") for uri in files} == set(now)`, verify materialized directory contains exact `set(now)` with matching SHA-256 bytes, and align `KnowledgeState.manifest_sha256` with PR #49's canonical formula: `sha256(json.dumps(sorted([{"filename": f, "sha256": h} ...], key=filename), ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode())`.
4. **Candidate OpenAPI `PUT /wiki/{filename}` Precondition Defect (`specs/contracts/knowledge-lifecycle.openapi.candidate.json`)**:
   - `GET /wiki/lifecycle` declares `knowledge_revision` minimum `0` and `ETag` pattern `^"[0-9]+"$`, but `PUT /wiki/{filename}` previously restricted `If-Match` to `^"[1-9][0-9]*"$`, blocking first-article creation on an empty library (`knowledge_revision == 0`). Fixed in this candidate to `^"[0-9]+"$`.
5. **FastAPI Route Precedence (`lore_library/knowledge_api.py:140`)**:
   - `GET /v1/libraries/{library_id}/wiki/{filename}` currently captures `GET /v1/libraries/{library_id}/wiki/lifecycle` with `filename="lifecycle"` and returns `422 invalid-input` against `FILE_NAME`. When implementing lifecycle routes, `GET /wiki/lifecycle` MUST be registered before `GET /wiki/{filename}` (and future relaxed article naming MUST reserve `lifecycle` and `generate` or avoid path collisions).

## 3. Candidate Additive Migration Blueprint (`0004_personal_lifecycle.sql` — Not Yet Applied)

Kept in documentation until CP1/CP2 approval so existing `repository.check_ready()` and `migrate.expected_history()` remain untouched.

```sql
-- 1. Allow positive replacement versions while preserving existing rows and SELECT/INSERT-only runtime grants.
ALTER TABLE public.raw_source DROP CONSTRAINT raw_source_version_check;
ALTER TABLE public.raw_source ADD CONSTRAINT raw_source_version_check CHECK (version >= 1);
ALTER TABLE public.raw_source ADD CONSTRAINT raw_source_library_id_id_key UNIQUE (library_id, id);

-- 2. Scoped mutable lifecycle relation (runtime: SELECT, INSERT, UPDATE only — never DELETE).
CREATE TABLE public.raw_source_lifecycle (
    source_id uuid PRIMARY KEY,
    library_id uuid NOT NULL REFERENCES public.library (id) ON DELETE RESTRICT,
    predecessor_source_id uuid,
    FOREIGN KEY (library_id, source_id) REFERENCES public.raw_source (library_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (library_id, predecessor_source_id) REFERENCES public.raw_source (library_id, id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'superseded', 'removed')),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (predecessor_source_id IS NULL OR predecessor_source_id <> source_id)
);

-- Enforce single successor per predecessor edition at database level.
CREATE UNIQUE INDEX raw_source_lifecycle_single_successor
    ON public.raw_source_lifecycle (predecessor_source_id)
    WHERE predecessor_source_id IS NOT NULL;

CREATE INDEX raw_source_lifecycle_library_status
    ON public.raw_source_lifecycle (library_id, status, source_id);

-- Backfill legacy sources as current, version 1, predecessor NULL.
INSERT INTO public.raw_source_lifecycle (source_id, library_id, predecessor_source_id, status, revision, updated_at)
SELECT id, library_id, NULL, 'current', 1, created_at
FROM public.raw_source
ON CONFLICT (source_id) DO NOTHING;

-- 3. Per-library current corpus and knowledge revisions (no compulsory full Wiki history).
CREATE TABLE public.library_knowledge_state (
    library_id uuid PRIMARY KEY REFERENCES public.library (id) ON DELETE RESTRICT,
    corpus_revision bigint NOT NULL DEFAULT 0 CHECK (corpus_revision >= 0),
    knowledge_revision bigint NOT NULL DEFAULT 0 CHECK (knowledge_revision >= 0),
    generation_corpus_revision bigint CHECK (generation_corpus_revision IS NULL OR generation_corpus_revision >= 0),
    manifest_sha256 text CHECK (manifest_sha256 IS NULL OR manifest_sha256 ~ '^[0-9a-f]{64}$'),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

-- Conservative backfill: legacy Wiki gets knowledge_revision=1 and generation_corpus_revision=NULL (freshness=unknown).
INSERT INTO public.library_knowledge_state (library_id, corpus_revision, knowledge_revision, generation_corpus_revision, manifest_sha256)
SELECT
    l.id,
    CASE WHEN EXISTS (SELECT 1 FROM public.raw_source s WHERE s.library_id = l.id) THEN 1 ELSE 0 END,
    CASE WHEN EXISTS (SELECT 1 FROM public.wiki_article w WHERE w.library_id = l.id) THEN 1 ELSE 0 END,
    NULL,
    NULL
FROM public.library l
ON CONFLICT (library_id) DO NOTHING;
```

## 4. Concurrency, Locking & Failure Protocol

- **Locking order (preserving QA #48)**: `_index_lock` -> DB transaction (`library FOR UPDATE` -> `library_knowledge_state FOR UPDATE` / `raw_source_lifecycle FOR UPDATE`). Never hold a DB lock across model execution.
- **Replacement durability**: `SourceStore.publish(library_id, new_source_id, data)` runs before DB commit; known pre-commit error discards the newly published file; `commit-outcome-unknown` retains the published file without retrying.
- **Direct Wiki edit/delete + QMD rebuild**: Inside `_index_lock`, verify `If-Match` under DB `library FOR UPDATE`, apply atomic `wiki_article` upsert/delete + `library_knowledge_state` update (skipping bump and rebuild on byte-identical no-op), commit, then invoke synchronous QMD rebuild. Failed rebuild leaves committed Wiki intact and returns `index_current: false, index_error: "index-build-failed"`.

## 5. Product Lead: non-destructive B1 scope (supersedes conflicting pending entries)

Keep migration 0001–0003 checksums, raw_source SELECT/INSERT only. New lifecycle/state tables SELECT/INSERT/UPDATE only; protect() revokes DELETE/TRUNCATE in the migration transaction, startup verifies constraints and grants. Source replacement under library row lock checks actual version + 1 and current status, stale ETag 412, matching noncurrent predecessor 409. Source-only change increments corpus once, no Wiki revision or rebuild. Historical retained original only through explicit owner read; noncurrent sources excluded from active grounding. Wiki PUT/DELETE and POST /wiki/changes share atomic revision-bound transaction. Batch body {upserts: {filename: Markdown}, deletes: [filename]}, strong If-Match, same WikiMutation response; reject overlap, unsafe names, missing delete target (404); per-article UTF-8 byte limit 262144. No-op skips revision/rebuild; commit before rebuild, failure leaves committed Wiki and noncurrent index. Legacy nonempty manifest derives exact digest from committed articles on read, first actual mutation persists it; empty manifest null. Physical purge, metadata/history extension, knowledge network out of scope. Full details: issue #2 comment 7706054503.
