# LoreLibrary architecture

## Scope and boundaries

LoreLibrary is an independently operable knowledge management product. Its initial personal-library deployment is a trusted single-user service, with no required DomainBricks or AIComposeKit runtime. A service instance manages multiple independent logical libraries. The library identifier is a stable domain identity, not a database name, directory path, display name or deployment identifier.

The versioned HTTP API provides library management (LL-F17), managed raw-source ingestion (LL-F18), AI Wiki generation (LL-F19), lexical indexing and search (LL-F20), and the initial SourceRef/resolution and evidence-grounded answer path (LL-F22). These capabilities remain separable; a library can be managed without configuring the source or model runtime. Broader knowledge lifecycle, federation and standalone UI remain separate capabilities.

## Data authority and isolation

PostgreSQL is authoritative for library identity and lifecycle, source metadata and immutable source identity/version/digest, and committed derived Wiki articles. A configured service-owned local filesystem root is authoritative for original source bytes. Each source file has a deterministic library-UUID/source-UUID key; filenames are display metadata. Source reads require committed metadata scoped to the library and validate original bytes against that metadata. The source module owns file access and publication; consumers depend on source identity and read contracts, not physical paths. File publication precedes the metadata commit; unknown commit outcomes retain the file. Unreferenced files are not visible resources. Consistent backup/restore of the database and source root is an operator responsibility. No database copy of the original bytes, general storage framework, or automatic file watcher is required.

Wiki generation uses original content through the source boundary. PostgreSQL stores the committed Wiki; QMD's library-scoped lexical collections and materialized files are disposable derived state. A current index corresponds to the committed Wiki revision/content manifest after successful build. SourceRef is stable across retrieval and answering: library UUID, source UUID, immutable version, content digest and inclusive original-line range. All resources carry explicit library ownership; one library must not read or mutate another's resources.

The single-user trust boundary is the local host/operator. Bind the development service to loopback; do not expose it across a network or trust domain. Logical library isolation is not multi-user authorization. The external identity and authorization adapter (LL-F36) is required before real multi-user or cross-trust-domain deployment. Do not accept caller-supplied identity, ownership, status, revision or server timestamps as writable metadata.

## On-disk personal library (LL-L2a)

`lore_library/library_disk.py` and `lore_library/library_git.py` hold a personal library as one directory that is one local Git repository: `library.json`; `raw/<source id>/original` with `source.json`; `wiki/<NN>-<slug>.md` with `_articles.json`; `log.md`; and `.lore/`, which Git ignores. The module is delivered with its tests only. The service does not use it yet: it is not connected to the HTTP API, to `sources` or to `Repository`, and the PostgreSQL implementation above remains the only one in use ([lore-library#124](https://github.com/Stellatopia/lore-library/issues/124)).

The module keeps these rules, each covered by `tests/test_library_disk.py` or `tests/test_library_git.py`:

- A library is never created or opened inside another repository, and the top level Git names for it is its own directory.
- Git runs only through `library_git.py`: with `-C` and the library directory, without any `GIT_*` variable of the caller, without global or system configuration, hooks or signing, and with the committer `LoreLibrary <lore@localhost>`.
- One successful write (`create`, `ingest`, `publish`) is one commit whose subject is `<operation>: <summary>`. A failed write restores the files, the index and `library.json`, and adds no commit. Objects that `git add` wrote for the failed write stay unreferenced in `.git/objects` until Git prunes them. When the commit may exist although the write failed (`commit-outcome-unknown`), nothing is undone.
- `publish` replaces the whole Wiki: it writes the next one to `wiki/.staging`, hands that directory to the caller's verification, moves the files into place, writes `_articles.json` and commits.
- `log.md` receives the line of a write once its commit exists, so the newest line is part of the next commit.
- Every path below the library is opened one level at a time without following a symbolic link. Listings skip `.git` and the dot directories of the module.
- Writes of one instance are serialized. Writes from several processes are not coordinated. A write ended by a crash leaves `wiki/.staging`, `wiki/.previous` or `.lore/index.*` behind, and later writes are refused until they are removed.

Not decided yet, tracked in the Issue: who configures the root of the library directories, how `revision` in `library.json` relates to the ETag of the API, and how very large originals are handled.

## Implementation direction

- Python 3.12, FastAPI and PostgreSQL 16; uv manages product dependencies and a reproducible application lock.
- Prefer synchronous API handlers with synchronous psycopg 3 access, explicit transactions and parameterized SQL. Keep API DTOs, application behavior and database access logically distinct; use a small cohesive module, not a mandatory generic framework, ORM or distributed service architecture.
- Versioned transactional SQL migrations run separately using authorized migration authority. The service uses only the environment's runtime login. A product migration mechanism must record applied versions and fail safely; repeated startup must not require DDL or elevate privileges.
- Use stable UUID identity, database constraints for persisted invariants, optimistic revisions and UTC timestamps. The API contract specifies the observable behavior.
- Validate configuration and database/schema readiness before admitting requests. Bound connection and statement waits and close owned resources after requests and on shutdown. Do not log secrets or raw database errors.
- OpenCode is the initial replaceable model-execution adapter; QMD is the initial lexical-search adapter. Use a private runtime directory, explicit minimal child environment and effective tool/context isolation. The model runtime token binds a single active run to a library and allowed operations. Source text is untrusted data. Runtime token checks and tool permissions are application boundaries, not a complete OS sandbox. The service remains trusted-local, single-process for the initial runtime; no cross-trust-domain deployment or public model runtime surface.
- The model runtime's native instruction and catalog loading is switched off in the child environment, its service-owned configuration directory is checked before every run, and a catalog cache is preinstalled by the deployment; the runtime must never be left to fetch or read context of its own. Verified against the pinned runtime version; a runtime upgrade re-verifies these paths before use.
- Keep model and QMD availability independent: source ingestion/resolution and committed Wiki reads need neither; index build/status need QMD but not model credentials; lexical search needs QMD and source reads; generation needs the model and source reads, with QMD optional for post-publication indexing; ask needs both. A shared configured runtime root may contain separate private subdirectories, but missing optional binaries/configuration must not disable unrelated capabilities. No capability registry or service split. See the knowledge specification for exact failure semantics.
- Preserve the established F17 migration/runtime separation. Source metadata requires SELECT/INSERT only; deny UPDATE/DELETE/TRUNCATE. Wiki replacement uses only required data privileges. Do not change the applied F17 migration or grant runtime DDL or history writes.
- Reuse the independently accepted [Python/PostgreSQL environment](https://github.com/Stellatopia/domain-bricks/tree/d59ebb31ef111088f6230da5d27519679c8c1621/environments/python-postgresql). Development and test databases are separate; no shared-cluster reprovisioning or destructive environment verification is necessary for consumer work.

## Rationale and trade-offs

A shared relational database minimizes deployment and operational cost and gives atomic metadata changes. Managed local files preserve ordinary file storage and avoid database blob duplication while allowing a storage-neutral source contract. The trade-off is that filesystem publication and metadata commit cannot be one transaction; the file-first ordering favors retaining recoverable unreferenced bytes over losing committed content. A small bounded synchronous source write and documented offline recovery suffice for this deployment. Stable identity and explicit ownership preserve future portability without promising migration or physical isolation. A synchronous implementation is sufficient for the initial CRUD and lifecycle workload and avoids unnecessary async resource management. An ORM or connection pool may be adopted later if demonstrated benefit justifies its cost. The local trust model reduces initial authentication complexity but intentionally excludes remote/multi-user deployment.

## Contracts

[Library management specification](../../../specs/library-management.md), [Raw source ingestion](../../../specs/raw-source-ingestion.md) and [Knowledge pipeline](../../../specs/knowledge-pipeline.md) define the delivered scope and observable contracts. Product-specific dependencies, exact versions, operational limits and migration tooling are verified and recorded before implementation. No future capability or production readiness is implied by this architecture.
