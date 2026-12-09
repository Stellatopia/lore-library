# Local development

LL-F17 implements empty-library management on a trusted local instance. Use the adopted
[Python/PostgreSQL environment](https://github.com/Stellatopia/domain-bricks/tree/d59ebb31ef111088f6230da5d27519679c8c1621/environments/python-postgresql)
and its authorized migration and runtime connections. The service is not a multi-user or
network-facing deployment.

## Setup and run

From the repository root, install the locked dependencies using `uv sync --frozen`.
Supply connection information through the environment or the approved local credential
mechanism. Never commit credentials or copy them to execution reports.

- `LORE_LIBRARY_MIGRATION_URL`: explicit migration authority connection to the intended
  LoreLibrary database. Run `uv run python -m lore_library.migrate` once per schema change.
  Migration versions and SHA-256 checksums of the original SQL bytes are recorded in
  `schema_migration`; each SQL migration and its ledger entry commit together.
  Runtime logins can read but not modify migration history. Applied SQL files are
  immutable. Repeating the command validates the ledger and is a no-op for applied
  versions; incompatible or changed applied history is rejected. Startup
  also validates the complete ledger against the packaged SQL files.

  A pre-checksum ledger is refused rather than silently backfilled. For an existing
  pre-release development or test database, stop consumers and arrange an authorized,
  transactional ledger-only transition after verifying the originally applied SQL
  bytes, actual schema and existing version record. Do not derive historical checksums
  merely from the current files or reset shared databases.
- `LORE_LIBRARY_DATABASE_URL`: runtime connection to the migrated database. This login
  must not have schema/database creation authority. The service never runs migrations.
- `LORE_LIBRARY_HOST`: loopback only, default `127.0.0.1`.
- `LORE_LIBRARY_PORT`: default `8000`.

Run `uv run python -m lore_library`. The service refuses startup when the required
configuration, database or schema is unavailable or incompatible. Connection attempts
are bounded to five seconds per host; statement and lock waits are bounded to five
seconds. Use the authorized single-endpoint local database configuration.
The service admits up to four concurrent database transactions per repository; admission
waits at most five seconds, then returns `503 persistence-unavailable` before opening
a connection. On termination Uvicorn stops accepting requests and allows up to 30
seconds of graceful drain; on expiry it reports a timeout and cancels pending ASGI
tasks. Synchronous database operations retain their own connection and statement
bounds and close their connections in the transaction cleanup path. Cancellation
is not a guarantee that a mutation rolled back. This is not an end-to-end request SLA.

The [API specification](../../specs/library-management.md) and
[OpenAPI contract](../../specs/contracts/library-management.openapi.json) describe the
six business operations. The served contract is available at `/openapi.json` and the
interactive API documentation at `/docs`.

## Verification

Use the dedicated LoreLibrary test database, not the development database. Apply the
product migrations with separate, authorized migration authority before running
the shared runtime tests. Set `LORELIBRARY_TEST_DATABASE_URL` to the test runtime
connection. For the required migration/failure tests, use the approved local Unix
socket migration authority in `LORELIBRARY_TEST_ADMIN_URL`; obtain applicable authority
for disposable database/role operations. Do not reset shared stores.

Run `uv run ruff check .`, `uv run ruff format --check .`, and `uv run pytest`.
Missing inputs or unexecuted required tests do not establish acceptance. Preserve actual
Red/Green and regression evidence against the approved protected test baseline.
