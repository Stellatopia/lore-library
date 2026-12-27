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

## Verification

Use the dedicated LoreLibrary test database, not the development database. Apply the
product migrations with separate, authorized migration authority before running
the shared runtime tests. Set `LORELIBRARY_TEST_DATABASE_URL` to the test runtime
connection. For the required migration/failure tests, use the approved local Unix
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

`pyproject.toml` runs pytest under pytest-xdist (`-n auto --dist loadgroup`). Tests whose
fixtures reach the test database are pinned to one worker, because the test login admits five
concurrent connections; all other tests are grouped by test module and spread over the other
workers. `tests/conftest.py` assigns the groups. Pass `-n0` to run serially.

## Selecting tests for a change

The full non-model suite is for the final acceptance of the release source branch
`feature/library-on-disk` (phase one) or `feature/knowledge-network` (phase two) merging into
`main`, and it is bound to the designated candidate. CI runs it for a pull request in this
repository from `feature/library-on-disk` or `feature/knowledge-network` into `main` (same
repository, not a fork) and through the manual `workflow_dispatch` entry. The manual entry
requires the candidate PR number and the fixed source/target SHAs, checks out
`refs/pull/<PR>/merge`, and verifies the candidate before and after the suite. Pull requests
to other branches, fork pull requests and main pushes run only the tests selected for the
change. A person can also run the full non-model suite locally
with `tools/local_acceptance.py`; see [Local full acceptance](#local-full-acceptance).

`tools/test-selection.toml` maps source paths to test files, lists the paths that explicitly
select every non-model test, declares documentation-only changes and their doc checks, holds
the fixed smoke set for upload -> compile -> relations -> search -> ask, and binds the
`[acceptance]` required tests for the full acceptance entry. `[callers].narrow` lists private
implementation modules whose ordinary edits keep their direct mapping and explicit related
regressions but do not expand to the mapped tests of every direct importer; deleting or renaming
them still expands the old importers.

Select and run the tests of a commit range (the right side is `HEAD` or the given commit):

```sh
uv run python tools/select_tests.py origin/feature/library-on-disk...HEAD
uv run python tools/select_tests.py origin/feature/library-on-disk...HEAD --run
uv run python tools/select_tests.py --smoke --run
```

The selected set is the union of the tests mapped to the changed files (including direct
`lore_library/` callers and test modules importing a changed test helper), the acceptance-item
tests named in the pull request body, and the smoke set with `--smoke`. A deleted file is
still a change: it is matched by its old path, and the direct callers of a deleted
`lore_library/` module and the test modules importing a deleted test module are read from
the old side of the range; only existing test modules can be selected. Name acceptance-item
tests in the pull request body between these markers, one pytest node id or test path per line:

```markdown
<!-- lorelibrary-acceptance-tests
tests/files/test_sources.py::test_the_shortest_way_from_making_a_library_to_reading_a_source
-->
```

Pass the body with `--pr-body-file FILE` or `--pr-body-env VAR` (CI passes the pull request
body through `PR_BODY`). Documentation files and Python files whose code is unchanged outside
docstrings and comments select no tests: the doc checks in the map run with `--run`, and the
reason is printed. Real-model tests are never selected.

Exit codes: `0` a valid selection was produced (with `--run`, tests or doc checks passed),
`1` the selected tests or doc checks failed, `2` usage/map/git error, `3` some changed file has
no corresponding test in the map (the files are listed), `4` no changes in the range or nothing
was selected. Codes `3` and `4` are never a pass. `--only-under PREFIX` and
`--exclude-under PREFIX` partition the same selection into two disjoint groups: the
files-storage job runs only `tests/files`, the other job runs the remaining selected tests. An
empty group is reported as not run (`未执行`) and is never counted as a test pass; a failed
selection (codes `2`–`4`) still fails both groups. `--list-file FILE` writes the selected tests
one per line for CI.

## Local full acceptance

Run the full non-model suite locally from a detached, clean merge worktree of the designated
candidate: a PR in this repository from `feature/library-on-disk` or `feature/knowledge-network`
into `main`, merged as `git merge --no-ff` at the fixed source and target SHAs. Pass the PR
number and those SHAs through the environment; the script accepts no command-line arguments:

```sh
SOURCE_BRANCH=feature/library-on-disk  # or feature/knowledge-network
git fetch --no-tags origin "$SOURCE_BRANCH" main
SOURCE_SHA=$(git rev-parse "origin/$SOURCE_BRANCH")
TARGET_SHA=$(git rev-parse origin/main)
git worktree add --detach /tmp/lore-acceptance-<编号> "$TARGET_SHA"
cd /tmp/lore-acceptance-<编号>
git -c user.name=acceptance -c user.email=acceptance@local merge --no-ff --no-edit "$SOURCE_SHA"
LORELIBRARY_ACCEPTANCE_PR=<PR号> \
LORELIBRARY_ACCEPTANCE_SOURCE_SHA="$SOURCE_SHA" \
LORELIBRARY_ACCEPTANCE_TARGET_SHA="$TARGET_SHA" \
python3 tools/local_acceptance.py
```

The local entry reads the pull request through an authenticated `gh` (`gh api`); the PR must be
readable from this repository. Before running any command the script verifies that the PR is
open and is in this repository, that its source branch is `feature/library-on-disk` or
`feature/knowledge-network` and its target branch is `main`, that `origin` has
that PR head at the fixed source SHA and those branch tips at the fixed source/target SHAs,
that HEAD is a two-parent merge commit with parents target then source, that HEAD's tree equals
the actual `git merge-tree` of source into target, and that the worktree is clean. Missing or
mismatched candidate settings are refused with exit code `2` before any command runs. After
all steps, the script checks the candidate, PR, remote branches, HEAD and worktree again; a
change during the run is a failure (exit code `1`), never a pass. The script prints the
candidate commit, binding (PR, source/target/merge SHAs, merge tree), versions of Python, git
and uv, the executed items with their return codes, the JUnit counts and required-test results,
and the final exit code.

The script mirrors the workflow's full non-model steps in this checkout: `uv sync --frozen`,
`uv run ruff check .` and `uv run ruff format --check .`, then the whole `tests/files` suite
with `uv run pytest -q tests/files`. All `LORE_LIBRARY_*`, `LORELIBRARY_TEST_*` and candidate
variables are removed from those commands, so no model opt-in, service setting or candidate
environment reaches them. Each pytest stage writes JUnit evidence to a private temporary
directory; every test listed under `[acceptance]` in `tools/test-selection.toml` must be
collected and pass. A missing, skipped or failed required test fails the stage even if pytest
exits `0`. Other capability skips (for example real model or QMD on a machine without them)
may remain and are listed in the summary.

The database suite runs only when an explicit local test database is configured:

- `LORELIBRARY_TEST_DATABASE_URL`: loopback PostgreSQL URL for the `lore_library_test` database
  with the `lore_library_test` login.
- `LORELIBRARY_TEST_ADMIN_URL`: Unix-socket libpq conninfo for the `postgres` migration
  authority, or the same authority on this machine's loopback (for a local container).
- `LORELIBRARY_TEST_CLUSTER_ID`: decimal `pg_control_system().system_identifier` of that
  private cluster.

When all three are present and valid, the script migrates the test database from the admin URL
and runs the full `tests` suite with only those test settings; model and production variables
stay absent. The required database tests in `[acceptance]` prove that migration and database
regressions actually ran. When any of the three is missing, the database suite is listed under
「没跑」 with the missing names and the script still runs the other steps to the end. A present
value that does not name the loopback test database, the test login, the Unix-socket or loopback
`postgres` authority or a numeric cluster ID is refused with exit code `2` before any command
runs; production variables are never read as test database settings.

The final summary always prints the versions, the candidate commit and binding, and separately
lists 「通过」, 「没跑」 and 「失败」. Exit codes: `0` every step ran and passed, `1` a step or the
candidate recheck failed, `2` configuration or usage error (including missing or wrong
candidate binding), `3` every step that ran passed but the database suite was not run. Code
`3` is incomplete, not a pass.

Record the candidate commit as the full SHA printed by the script (`候选提交: <sha>`) together
with the worktree state (`工作区干净`) and the binding line. Run it on a separate clean detached
worktree of the candidate merge, not on another branch. Keep the summary and exit code with
that SHA in the final acceptance record or pull request comment.

## 用通用 API 决定一批 Wiki 变更

在隔离测试库准备同一候选批次和两个关联网络。将 `API` 设为测试实例根地址，`A`、`B` 设为两个网络 ID，`LIB`、`CHANGE` 设为管理预览确认过的库和候选版本。两个网络分别使用各自在查看时取得的 `selected_at`。以下示例使用 Bash、curl 和 jq。

```bash
ticket() {
  curl -fsS "$API/v1/networks/$1/pending?type=wiki" |
    jq -ce --arg lib "$LIB" --arg change "$CHANGE" '
      .items[] | select(.library_id == $lib and .change_id == $change)
      | {type,library_id,change_id,version,selected_at}'
}
a=$(ticket "$A") && b=$(ticket "$B") || exit 1
curl -fsS --json "$a" "$API/v1/networks/$A/approve" | jq .
curl -fsS --json "$b" "$API/v1/networks/$B/approve" | jq .
```

A 的响应列出仍待批的 B。B 的末票返回发布提交和逐网索引进度，重复提交同一票可读取进度。若要验证拒绝，在另一待审批次预览后重新取得票据，以以下调用替代 B 的批准。返回值保留首个拒绝原因，旧版 Wiki 继续可读。

```bash
curl -fsS --json "$(jq -c '. + {reason:"引文需要补充"}' <<< "$b")" \
  "$API/v1/networks/$B/reject" | jq .
```
