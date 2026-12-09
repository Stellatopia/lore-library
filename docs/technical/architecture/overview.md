# LoreLibrary architecture

## Scope and boundaries

LoreLibrary is an independently operable knowledge management product. Its initial personal-library deployment is a trusted single-user service, with no required DomainBricks or AIComposeKit runtime. A service instance manages multiple independent logical libraries. The library identifier is a stable domain identity, not a database name, directory path, display name or deployment identifier.

The versioned local HTTP API exposes library management (LL-F17) and raw source ingestion (LL-F18). Derived knowledge, search, federation and standalone UI remain separate capabilities. Managing an empty library does not require external AI or retrieval components.

## Data authority and isolation

PostgreSQL is authoritative for library identity, metadata, lifecycle status, revision and timestamps. Each library owns its knowledge resources; all future source and knowledge records must have explicit library ownership. A library's operations must not mutate another library. Raw source identity, ownership, metadata and original bytes are authoritative in the same PostgreSQL database. A source has a stable UUID, immutable content version 1 and an explicit foreign key to its owning library. Source reads are scoped by both IDs. Ingestion locks the owning library row and checks its active status in the same transaction as insertion; archive/restore and ingestion therefore serialize without changing the library metadata revision for source creation. Archive retains all owned sources and permits reads. No per-library database, file directory or service is provisioned.

The single-user trust boundary is the local host/operator. Bind the development service to loopback; do not expose it across a network or trust domain. Logical library isolation is not multi-user authorization. The external identity and authorization adapter (LL-F36) is required before real multi-user or cross-trust-domain deployment. Do not accept caller-supplied identity, ownership, status, revision or server timestamps as writable metadata.

## Implementation direction

- Python 3.12, FastAPI and PostgreSQL 16; uv manages product dependencies and a reproducible application lock.
- Prefer synchronous API handlers with synchronous psycopg 3 access, explicit transactions and parameterized SQL. Keep API DTOs, application behavior and database access logically distinct; use a small cohesive module, not a mandatory generic framework, ORM or distributed service architecture.
- Versioned transactional SQL migrations run separately using authorized migration authority. The service uses only the environment's runtime login. A product migration mechanism must record applied versions and fail safely; repeated startup must not require DDL or elevate privileges.
- Use stable UUID identity, database constraints for persisted invariants, optimistic revisions and UTC timestamps. The API contract specifies the observable behavior.
- Validate configuration and database/schema readiness before admitting requests. Bound connection and statement waits and close owned resources after requests and on shutdown. Do not log secrets or raw database errors.
- Reuse the independently accepted [Python/PostgreSQL environment](https://github.com/Stellatopia/domain-bricks/tree/d59ebb31ef111088f6230da5d27519679c8c1621/environments/python-postgresql). Development and test databases are separate; no shared-cluster reprovisioning or destructive environment verification is necessary for consumer work.

## Rationale and trade-offs

A shared relational database minimizes deployment and operational cost. For bounded, small UTF-8 source files, PostgreSQL bytea preserves original bytes and commits them with identity and metadata atomically, avoiding filesystem/database dual-write recovery. The application calculates SHA-256 from original bytes and verifies length and digest on content reads. Metadata listing never loads raw bytes. No separate object store, generic storage adapter, parser framework or deduplication service is needed. Future large-file storage or generated wiki/index layout is a separate design decision; stable resource contracts do not expose storage paths. Stable identity and explicit ownership preserve future portability without promising migration or physical isolation. A synchronous implementation is sufficient for the initial CRUD and lifecycle workload and avoids unnecessary async resource management. An ORM or connection pool may be adopted later if demonstrated benefit justifies its cost. The local trust model reduces initial authentication complexity but intentionally excludes remote/multi-user deployment.

## Contracts

[Library management](../../../specs/library-management.md) and [raw source ingestion](../../../specs/raw-source-ingestion.md) define the local API capabilities. Their standalone OpenAPI documents have disjoint paths and compatible shared schemas; the implemented service publishes their combined v1 API without changing existing library operations. Product-specific dependencies, exact versions, operational limits and migration tooling are verified and recorded before implementation. No future capability or production readiness is implied by this architecture.
