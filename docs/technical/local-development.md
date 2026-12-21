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

  Migration `0002` withdraws `UPDATE`, `DELETE` and `TRUNCATE` on `raw_source` from every
  non-owner grantee of the migrated database: originals are immutable for the runtime login,
  which keeps `SELECT` and `INSERT` only. Startup refuses a runtime login that could modify
  originals or migration history.

The knowledge pipeline ([specification](../../specs/knowledge-pipeline.md),
[raw source ingestion](../../specs/raw-source-ingestion.md)) adds these optional settings.
Each capability checks only what it needs; a missing dependency answers `503`.

- `LORE_LIBRARY_SOURCE_ROOT`: service-owned local directory for original source bytes,
  keyed `<library UUID>/<source UUID>`. Without it, library management and metadata reads
  work while upload, content reads, resolution, search, generation and answers answer
  `503 persistence-unavailable`. A configured root that is missing, not a directory, a
  symlink or not writable refuses startup. Back it up together with the database, service
  stopped. Orphan files of interrupted requests are invisible; inspect and remove them
  offline only after proving no committed metadata references them.
- `LORE_LIBRARY_RUNTIME_DIR`: private directory for the model runtime, its run traces and
  the lexical index. Without it, generation, answers, index and search answer
  `503 runtime-unavailable`.
- `LORE_LIBRARY_QMD_BIN`: QMD executable for index status, build and lexical search.
- `LORE_LIBRARY_OPENCODE_BIN`, `LORE_LIBRARY_MODEL` (`provider/model`),
  `LORE_LIBRARY_LLM_BASE_URL`, `LORE_LIBRARY_TOKEN_COMMAND`: the model adapter and the
  explicitly authorized provider. All four are required for generation and answers; the
  product has no provider default. The credential command runs once per model run and its
  output reaches the model process only through its environment. `LORE_LIBRARY_MODEL_VARIANT`
  optionally selects the exact provider reasoning variant `low` and `LORE_LIBRARY_MODEL_OUTPUT_LIMIT`
  optionally bounds output tokens (decimal digits, 1–32000). Omit either variable to retain the
  corresponding runtime default; an explicitly empty or invalid value refuses the model capability.
  When configured, the output ceiling uses the initial profile's conservative 200000-token client
  context bound. Enable that profile only for a compatible authorized model/provider; the bound is
  not the provider's maximum and does not constrain total run usage.
  `LORE_LIBRARY_API_URL` names this service for the model's loopback tools (default
  `http://127.0.0.1:8000`).
  The runtime's public model catalog cache (`<runtime>/opencode/cache/opencode/models.json`)
  must be preinstalled by the deployment: without it the runtime fetches a public catalog at
  start. Preinstall a valid catalog and the pinned runtime's plugin SDK (including its package
  metadata, lockfile and installed dependencies) in the private runtime tree; do not rely on
  runtime installation. Reject malformed or missing assets, unexpected configuration entries and
  untrusted path escapes before credential acquisition and every model launch. The configuration
  directory may hold only `opencode.json`, `package.json`, `package-lock.json`, `node_modules` and
  the optional `.gitignore` that pinned OpenCode 1.19.6 writes on startup. Its exact bytes are
  `node_modules\npackage.json\npackage-lock.json\nbun.lock\n.gitignore` (LF separators,
  no final newline). Only that content in a regular non-symlink file is admitted; any other
  content, link, file type or unexpected entry refuses the run before credential acquisition
  and launch. Symbolic links are refused in the service-owned directories and files, and an
  SDK link must resolve inside `node_modules`. A generated plugin or configuration file that no longer matches
  the product is refused and never repaired or deleted: remove it to let `prepare` write it again.
  On model timeout the service kills the model process group, descendants included. Native
  disabling flags are not network isolation. Verify effective scoped tools and no fallback with the
  actual pinned binary in an approved isolated environment.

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

## macOS setup

On a Mac, PostgreSQL runs in a container whose Unix socket no host process can open, so the
environment differs from the adopted one above. `scripts/dev-setup.sh` builds it and can be
repeated: every step first looks for what it would create, and a second run changes nothing.
It needs Docker Desktop running and `node`, `npm`, `git`, `curl` and `python3` on `PATH`. It uses
no sudo and changes no system, shell or npm configuration.

The `python3` on `PATH` runs the script itself and needs to be 3.9 or later; an older one is
refused before anything is created. The product is not imported by that interpreter: it runs only
under the locked environment, whose Python 3.12 uv supplies.

| Step | What the script leaves behind |
| --- | --- |
| Tools | uv 0.14.0 is unpacked from its release archive after its published checksum is verified, into `$XDG_BIN_HOME` or `~/.local/bin`; only `uv` and `uvx` leave the archive. A new Mac has that directory neither on `PATH` nor in its shell configuration, so the script uses the uv it unpacked by its path for its own steps and finishes in one run. It then names the directory: add it to `PATH` before the commands below, or `uv` is not found in the shell. `@tobilu/qmd` 2.9.0 and `opencode-ai` 1.19.6 are installed globally with npm. npm runs no install script that its `allow-scripts` setting does not cover; the script neither changes that nor relies on the scripts, and checks each tool by running `--version`. |
| Project environment | `uv sync --frozen --python 3.12`. |
| Database | Container `lore-library-pg16` (`postgres:16`, volume `lore-library-pg16-data`) publishes `127.0.0.1:5433` only and trusts loopback connections, so no password authenticates anything. The script creates the logins and databases of the isolation contract that CI uses, verifies the contract and applies the migrations to `lore_library_dev` and `lore_library_test`. It never stops, removes or repairs anything: when another container or program already holds the port, it stops and names it. |
| Model runtime | `~/.local/share/stellatopia/runtime/` (or `$XDG_DATA_HOME/stellatopia/runtime/`), outside every repository and installed once for every checkout, receives the public model catalog at `opencode/cache/opencode/models.json` and the plugin SDK `@opencode-ai/plugin` of the pinned OpenCode version in `opencode/config/opencode/`. The script refuses a runtime directory inside a Git working tree. `opencode models` is not used: it does not write that catalog and adds a file to the configuration directory that the service refuses. |
| Settings | `~/.config/stellatopia/env/lore-library-dev.env` and `lore-library-test.env`, without any key. An existing file is kept. The development settings name the shared runtime directory and, below it, `source-root` for the originals the service stores. |

Run the tests with the generated settings:

```bash
uv run pytest
```

When `LORELIBRARY_TEST_DATABASE_URL` is not set, the shared fixtures read
`~/.config/stellatopia/env/lore-library-test.env` themselves and apply each of its variables that the
environment does not set. An environment that sets the variable never reads the file, as in CI, where
the variables come from the environment. A variable already set in the shell wins over the file, so
unset a stale `LORE_LIBRARY_*` or `LORELIBRARY_*` variable first; otherwise the shell value silently
wins. Without the variable and without the file, `uv run pytest` fails as before: the test database
is required. `admin_url` reads the same file when `LORELIBRARY_TEST_ADMIN_URL` is not set and the
file is there, so a selection that needs only the migration authority, such as
`uv run pytest tests/test_t09_migration.py`, runs instead of skipping every test. Without the file
those tests are skipped as before.

To run the service, fill in the three model settings at the end of `lore-library-dev.env`
(`LORE_LIBRARY_MODEL`, `LORE_LIBRARY_LLM_BASE_URL`, `LORE_LIBRARY_TOKEN_COMMAND`), then prove the
runtime directory with the product's own check, which reads no key and starts no model. The service
does not read the settings file, so these two commands pass it to uv:

```bash
uv run --env-file ~/.config/stellatopia/env/lore-library-dev.env python -c \
  "from lore_library.knowledge import opencode; from lore_library.knowledge.runtime import RuntimeSettings; opencode.prepare(RuntimeSettings.from_env())"
uv run --env-file ~/.config/stellatopia/env/lore-library-dev.env python -m lore_library
```

The runtime directory is shared. The service writes its own OpenCode configuration, sessions, run
traces and the QMD index into it, and it refuses a model run when that configuration no longer
matches its settings. One service instance therefore uses the directory at a time. A second
instance, for example one started from another checkout with another port, needs its own
`LORE_LIBRARY_RUNTIME_DIR` with the same catalog and plugin SDK preinstalled.

## Verification

Use the dedicated LoreLibrary test database, not the development database. Apply the
product migrations with separate, authorized migration authority before running
the shared runtime tests. Set `LORELIBRARY_TEST_DATABASE_URL` to the test runtime
connection; on macOS the shared fixtures read it from the generated settings file when the
variable is not set (see "macOS setup"). For the required migration/failure tests, use the approved local Unix
socket migration authority in `LORELIBRARY_TEST_ADMIN_URL`; obtain applicable authority
for disposable database/role operations. Do not reset shared stores. Tests that remove
run-owned content also need `LORELIBRARY_TEST_CLUSTER_ID`, the `pg_control_system()`
system identifier of that private cluster; the suite proves both logins are on it before
any write and never falls back to the runtime login. Set `LORE_LIBRARY_TEST_QMD_BIN` to
run the real-QMD tests; without it they are skipped and that coverage is not established.
The real-model tests run only with `LORE_LIBRARY_TEST_LLM=1` and every explicit setting
they refuse to guess; leave it unset for deterministic runs.

Run `uv run ruff check .`, `uv run ruff format --check .`, and `uv run pytest`.
Missing inputs or unexecuted required tests do not establish acceptance. Preserve actual
Red/Green and regression evidence against the approved protected test baseline.

On macOS the shared fixtures differ from CI in three ways:

- `LORELIBRARY_TEST_ADMIN_TRANSPORT=tcp` lets the migration authority be the loopback TCP
  endpoint instead of the socket directory. Every other proof is unchanged: the `postgres` login,
  no password, the superuser, and the cluster identity of both logins before any write. Without
  the variable a TCP authority is refused as before.
- The fixtures add `127.0.0.1` and `localhost` to `NO_PROXY` and `no_proxy` themselves. macOS proxy
  settings reach httpx for loopback addresses too, which keeps every shared service from becoming
  ready.
- Two cases of `test_timeout_does_not_leave_owned_wrapper_child_running` are skipped with a
  reason: the owned-group cleanup under test reads `/proc` after the kill, which only Linux
  provides. The cleanup is therefore not tested on macOS. The real-model tests are skipped as
  well: their loopback-only network boundary is proven through `/sys`, which only Linux provides.
