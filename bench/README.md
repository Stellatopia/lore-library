# Bench: fixed retrieval and answering cases

A measuring instrument for LoreLibrary ([lore-library#117](https://github.com/Stellatopia/lore-library/issues/117)).
One command runs a fixed set of search and ask cases against one running instance and writes a
result file with a summary table. Run it before and after a change (another retrieval method,
another model runtime, other ingestion logic) and compare the two tables.

The bench adds `bench/` only. It speaks HTTP to the instance, never imports the product package and
changes no product code. It needs Python 3.12 or newer and nothing beyond the standard library.

## What one run does

1. Creates one library per directory of `corpus/` and uploads its files. Every run makes new
   libraries, so runs never see each other's data.
2. Asks the instance to generate the Wiki of each library. On `main`, lexical search covers the AI
   Wiki only, so without a Wiki there is nothing to retrieve.
3. Makes the index of each library current (`POST /index`).
4. Runs every case of `cases.jsonl`, judges each returned reference against the expected one and
   measures the time of each request.
5. Writes `results/<UTC timestamp>.json` and `results/<UTC timestamp>.summary.md`.

`python bench/run.py --summarize results/<timestamp>.json` recomputes the summary from the case
results in the file and fails if it differs from the stored one. Every number of the table comes
from the `cases` array of the same file.

## Layout

| Path | Content |
| --- | --- |
| `corpus/<library>/<file>` | Original synthetic documents: one directory is one bench library |
| `corpus/README.md` | What the corpus contains and which traps are built in |
| `cases.jsonl` | One case per line: type, library, query and expected result |
| `run.py` | The runner, the offline selfcheck and the summary check |
| `scripted_model.py` | Prepares the scripted model for a run that must not call a model |
| `results/` | Result files of recorded runs |

## Prepare an instance

The instance needs PostgreSQL, QMD and a source root; a model is optional. The settings are those
of [local development](../docs/technical/local-development.md). The steps were run on macOS with
Homebrew; QMD was `@tobilu/qmd` 2.9.0.

```bash
# PostgreSQL 16, with the role and grants the CI workflow uses (.github/workflows/ci.yml).
# Trust authentication is acceptable only because the port is bound to loopback.
docker run -d --name lore-bench-pg -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_PASSWORD=bench \
  -p 127.0.0.1:5433:5432 postgres:16
docker exec -i lore-bench-pg psql -U postgres -v ON_ERROR_STOP=1 -f - <<'SQL'
CREATE ROLE lore_library_dev LOGIN PASSWORD 'bench' CONNECTION LIMIT 20
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE DATABASE lore_library_dev OWNER postgres ENCODING 'UTF8' TEMPLATE template0
  LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';
\c lore_library_dev
REVOKE ALL ON DATABASE lore_library_dev FROM PUBLIC;
GRANT CONNECT ON DATABASE lore_library_dev TO lore_library_dev;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO lore_library_dev;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE
  ON TABLES TO lore_library_dev;
ALTER ROLE lore_library_dev SET search_path = public;
SQL

# The service, migrated.
uv sync --frozen
LORE_LIBRARY_MIGRATION_URL=postgresql://postgres@127.0.0.1:5433/lore_library_dev \
  uv run python -m lore_library.migrate

# QMD, and two directories the service owns.
npm install -g @tobilu/qmd
mkdir -p "$RUNTIME" "$SOURCE_ROOT"
```

### With the scripted model: no model is called

The scripted model is the OpenCode stand-in of the product tests (`tests/fake_opencode.py`). It
receives one script per model turn: a plan with one topic per uploaded file, then one article per
topic. Each article restates every non-blank line of its file and cites that line. Retrieval and
citation mapping are then the real service code and the real QMD, over a Wiki whose text is fully
known. It costs nothing and repeats exactly.

It is not a model. It has no answering behaviour, so the bench never sends it an `ask` and marks
those cases `skipped`.

```bash
python bench/scripted_model.py --root "$SCRIPTED" --runtime "$RUNTIME" --source-root "$SOURCE_ROOT"
```

The command writes the stand-in under `$SCRIPTED`, seeds the runtime assets the service checks
before a model launch and prints five settings. Put them, with these, into the service environment:

```bash
LORE_LIBRARY_DATABASE_URL=postgresql://lore_library_dev:bench@127.0.0.1:5433/lore_library_dev
LORE_LIBRARY_HOST=127.0.0.1
LORE_LIBRARY_PORT=8010
LORE_LIBRARY_SOURCE_ROOT="$SOURCE_ROOT"
LORE_LIBRARY_RUNTIME_DIR="$RUNTIME"
LORE_LIBRARY_QMD_BIN="$(command -v qmd)"
LORE_LIBRARY_API_URL=http://127.0.0.1:8010
# the five printed settings:
LORE_LIBRARY_OPENCODE_BIN="$SCRIPTED/bin/opencode"
LORE_LIBRARY_MODEL=scripted/scripted-model
LORE_LIBRARY_LLM_BASE_URL=http://127.0.0.1:1/v1
LORE_LIBRARY_TOKEN_COMMAND="cat $SCRIPTED/key"
uv run python -m lore_library
```

If you keep the settings in a file for `uv run --env-file`, quote `LORE_LIBRARY_TOKEN_COMMAND`: an
unquoted value with a space is not read, the service then has no model and Wiki generation answers
`503 runtime-unavailable`.

### With the instance's own model

Configure the model adapter, model, endpoint and credential command as [local
development](../docs/technical/local-development.md) describes, and leave out `--scripted`. Every
`ask` case then runs a real model turn and costs tokens. The runner reports the model mode `real`.

### Without a model

Leave out the four model settings. Wiki generation answers `503 runtime-unavailable`, the runner
reports the model mode `none` and marks every `ask` case `skipped` with that reason.

## Run

```bash
python bench/run.py --selfcheck                    # corpus and cases only; no network
LORE_BENCH_BASE_URL=http://127.0.0.1:8010 python bench/run.py --scripted "$SCRIPTED"
LORE_BENCH_BASE_URL=http://127.0.0.1:8010 python bench/run.py            # the instance's own model
python bench/run.py --summarize bench/results/<timestamp>.json
```

| Option | Effect |
| --- | --- |
| `--library NAME` | Create and run only this corpus library (repeatable); cases of other libraries are `skipped` |
| `--no-generate` | Do not generate a Wiki; use it to measure an instance whose Wiki is produced elsewhere |
| `--out DIR` | Write the result files elsewhere than `bench/results` |

The exit status is 0 when the run completed, 1 when the instance refused a step and 2 when the
corpus, the cases or the arguments are invalid. A run whose cases fail is still exit 0: failures
are results.

## Read the results

Each case ends in exactly one outcome.

| Outcome | Meaning |
| --- | --- |
| `hit` 命中 | A hit was expected, and a returned reference names the expected file on a line inside the expected interval |
| `wrong_source` 错误来源 | A hit was expected; references came back but none is the expected one, or a version trap also named the other version |
| `miss` | A hit was expected and nothing was returned |
| `correct_refusal` 拒答正确 | A refusal was expected and no reference came back |
| `wrong_refusal` 拒答错误 | A refusal was expected and references came back |
| `error` | The instance answered other than HTTP 200, or the model run failed (`grounding_status` `failed`) |
| `unsupported` 不支持 | The case needs something the contract does not offer; the reason names it |
| `skipped` 跳过 | The case was not sent; the reason names why |

A reference matches when it has the UUID of the expected source in the library that was asked and
its line interval overlaps the expected interval. `miss` and `error` are not among the six outcomes
the issue lists: an expected hit with no answer, and an instance failure, fit none of them and are
kept apart on purpose.

For `search`, a case passes or fails on the `source_refs` of all returned hits. For `ask`, only a
`grounded` answer carries references: `insufficient_evidence` is a refusal and `failed` is `error`.
The text of an answer is not judged; `answer_contains` records whether given terms are in it.

**Rates.** `Hit`, `Wrong source` and `Miss` are shares of the decided cases that expect a hit.
`Refused` and `Refused wrongly` are shares of the decided cases that expect a refusal. Decided
means `hit`, `wrong_source`, `miss`, `correct_refusal` or `wrong_refusal`: `error`, `unsupported`
and `skipped` are counted but do not enter a rate.

**Latency.** `p50 ms` and `p95 ms` are linearly interpolated percentiles of the request time of the
HTTP 200 answers, measured from the runner.

**Version traps.** A version trap is passed only by a response that names no line of the other
version: the trap is exactly the presence of both. `top_hit_expected` tells whether the first hit
carried the expected source, and `other_version_refs` counts the references to the other version.

**Removal cases.** Each `after_revoke` case is run once before any removal would happen; the result
is stored as `before_removal` and shows whether the material is retrievable at all. The case itself
is `unsupported` until the contract offers a removal.

## Cases

One JSON object per line of `cases.jsonl`:

| Field | Required | Content |
| --- | --- | --- |
| `id` | yes | Unique, `^[a-z0-9][a-z0-9-]*$` |
| `type` | yes | `search` or `ask` |
| `category` | yes | `direct`, `version_trap`, `refuse`, `same_name` or `after_revoke` |
| `library` | yes | A directory of `corpus/` |
| `query` | yes | At most 500 characters for `search`, 2000 for `ask` |
| `expect` | yes | Either `{"hit": {"file", "lines", "anchor"}}` or `{"refuse": true}` |
| `top_k` | no | 1 to 20, default 5; `search` only |
| `other_version` | version traps | The file of the other version, in the same library |
| `answer_contains` | no | Terms an `ask` answer should contain; recorded, not judged |
| `phase` | no | `before_revoke` (default) or `after_revoke` |
| `revoke` | after `after_revoke` | The file that must be removed from the library first |
| `expect_before` | after `after_revoke` | The hit expected until the removal, in the `hit` form |
| `note` | no | Why the case exists |

`file` is relative to `corpus/` and must belong to the queried library. `lines` is `[start, end]`,
1-based and inclusive. `anchor` is text that must occur inside that interval; the selfcheck reports
the lines it is on when it does not.

| Category | Minimum | Expected | The trap |
| --- | --- | --- | --- |
| `direct` | 10 | A hit | None |
| `version_trap` | 5 | The version in force | Both versions are in the library and share most of their words |
| `refuse` | 5 | A refusal | Some are answered by another library: isolation |
| `same_name` | 5 | The copy in the library asked | A file of the same name with other content is in another library |
| `after_revoke` | 5 | A refusal | The file was removed from the library before the query |

`python bench/run.py --selfcheck` checks all of this offline: the corpus (UTF-8, no byte order mark,
valid file names, distinct stems per library, at least 12 documents in at least two libraries, all
three formats), every case field, every reference into the corpus, that each trap really exists,
and the minimum number of cases per category.

## Corpus rules

- Original and synthetic. No real company, employer, product or person.
- A fact stays on one line, because cases cite line intervals.
- Two files of one library do not share a file stem: the scripted Wiki needs one article identity
  per file.
- After editing, run the selfcheck and correct the `lines` of the affected cases.

## What `main` supports today (`91c461e`)

Observed with QMD 2.9.0 on macOS; the result files below hold the numbers.

- Search is BM25 over the committed Wiki, never over the uploaded originals. Without a model there
  is no Wiki and nothing to find.
- A library without Wiki articles never has a current index: QMD answers `No files found in
  collection` for an empty collection and the service counts that line as one indexed file, so
  `POST /index` reports `files_indexed: 1, current: false` and search answers `409 index-missing`.
- Nothing can remove a source from a library. Originals are immutable and no withdrawal, deletion
  or replacement exists, so the five removal cases are `unsupported`.
- Search has no notion of an unanswerable query. Whether anything comes back depends only on the
  Wiki text, and a hit needs every query term: `dome` returned four hits and `dome ski` none. The
  two refusal search cases pass because no Wiki line holds their terms. A query of function words
  alone (`and the of`) returned three `mapped` hits, each with verified references, at the BM25
  score 0.
- The source UUIDs inside citations are indexed like any other word, so a query term can be met by
  a UUID fragment: searching `8abc` returned exactly the article that cites the source
  `…-4be1-8abc-…`. Every run uploads the corpus anew with new UUIDs, and a query with a bare number
  can therefore change its outcome between runs: `version-03` ended `hit` in two runs and
  `wrong_source` in a third, over a Wiki that differed only in those UUIDs.

## Recorded runs

Made on 2026-12-18 (UTC) on macOS against `main` `91c461e` with the bench at `dd8a0a0`, PostgreSQL
16.16 in Docker and QMD 2.9.0. A stem names two files: `.json` holds every case with its response,
`.summary.md` the tables.

| Stem | Model | Outcomes of the 30 cases | What it shows |
| --- | --- | --- | --- |
| `20261218T202410Z` | scripted | 12 `hit`, 2 `wrong_source`, 2 `correct_refusal`, 5 `unsupported`, 9 `skipped` | Direct hits and same-name hits all pass; one version trap names both notices with the superseded one first; removal needs a contract operation |
| `20261218T202545Z` | none | 16 `error`, 5 `unsupported`, 9 `skipped` | Without a model there is no Wiki: search answers `409 index-missing` and ask `503 runtime-unavailable` |

Search took a median of 381 ms (p95 391 ms) in the scripted run.

## Limits

- With the scripted model the numbers describe retrieval and citation mapping over a line-by-line
  mirror of the originals. They say nothing about a model-written Wiki; measure that with the
  instance's own model.
- A search request runs three QMD commands (`collection list`, `ls`, `search`). Each took 110 to
  120 ms on this host whatever it did, so process start-up and not matching made up most of the
  375 ms per search.
- The corpus is small and English. It exercises the categories of the issue, not scale.
- A case whose query holds a bare number can end differently from run to run, because the UUIDs of
  its citations are new in every run and are indexed like text (see above). Compare a change on the
  whole table, not on one such case.
