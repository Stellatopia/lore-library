# ST-P1-BATCH-001 isolated evidence experiments

Base 91c461e. No deployed API change or protected baseline change. Candidate only.
The #48 QA baseline, #50/#54 lifecycle and #52/#55 query work stay on their own revisions.
F20 retains its exact rank. Test the snippet first. If insufficient, use F19 scan on the selected
same-library page and its scoped source catalog. Submit precise UUID, version, hash and inclusive
span to F22. Unrelated but authentic facts must not support the answer. No fallback to guessed text.
Only v1 immutable originals are supported by this baseline. A mutable source model would need
a page-generation snapshot of each source version. Relevance is a deterministic predicate for
the two synthetic color questions, not a general semantic judge.

Run from lab with the base Python environment: PYTHONPATH=.. python -m unittest -v

## Real retrieval replay

From a parent directory containing this checkout as ll and env/node_modules/.bin/qmd
(@tobilu/qmd 2.9.0, Node 26.15.0), set PY to the absolute Python executable in
the LL dependency environment. Use Docker with postgres:16 (tested 16.16).
Run bash ll/lab/replay-pg.sh tests/test_f20_index.py tests/test_f22_resolution.py
The private 0700 directory socket connects to the disposable container's Unix socket.
The app uses a least-privilege TCP login. The database and bridge are ephemeral.
Scripted Wiki generation, real served QMD and F22. Two trail.md files in separate libraries.
Expect snippet, page and insufficient for each. Run from ll against a live lab:
PYTHONPATH=. python lab/query.py PORT LIBRARY_UUID quartzlookupmarker beacon

## Graph boundary

Two original synthetic guides occupy separate LightRAG workspaces. Each has its own
source ID and raw digest. An operator-supplied allowlist bounds in-memory membership.
A request must retain authorization through result assembly. A stale graph alone must
never authorize a citation. No sync daemon, learned embeddings or generative extraction.
Install graph-requirements.txt in a Python 3.12 venv. Run python -m unittest test_membership test_light.

Run python network.py and python -m unittest test_network. The same question is
tokenized against FTS5 and used to select a one-hop LightRAG subgraph.
The relation is curated from two exact synthetic sentence forms. Entity matching
and the single question form are deliberately bounded. The raw snapshot is
checked against live library identity, version and bytes before returning the path.
Revocation invalidates this two-member graph. Rebuild for a different membership set.

## Evidence regression

From the checkout run python -m pytest tests/test_lab.py for the fast checks.
LL01–08 use original-line resolution and two deliberately different facts.
LL09 persists membership only for a single local writer. Reopening intersects
saved membership with the current allowlist. It never owns source files.
Run PYTHONPATH=.:lab python -m unittest test_light test_network in the graph
environment for LL10–14. The two-hop import accepts explicit venue and park
sentences. It checks each returned edge against its content chunk and the
original library, revision, line and SHA-256 after retrieval. FTS5 returns
entity keyword hits, not a second generated answer. No model extraction.

The PostgreSQL replay above uses two immutable originals, scoped to different
libraries. The same marker and beacon question must follow the changed fact
and line. Reuse each actual QMD response across predicates. This does not
exercise a mutable document update within one library. CI without QMD skips
the real replay. Keep that result separate from the fast suite.

## Query companion exit codes

`python lab/query.py PORT LIBRARY_UUID TERMS beacon|lantern` prints one JSON line. Exit 0: a result
(`snippet` or `page` with a verified reference, `empty` when search returned no hit, `insufficient`
when hits exist but none supports the question). Exit 2 `index-missing`, exit 3 `runtime-unavailable`
or `service-unreachable`, exit 4 `request-failed`; the line is `{"error", "http_status"}` and never
contains response text. Page text is reused for one library and file name within one query only.
Every reference is resolved again and a later query asks for the page again. Synthetic loopback
cases: PYTHONPATH=.:lab python -m pytest -q lab/test_query_cli.py.

## Evidence regression for #60

Original synthetic files are in `fixtures/evidence` (invented company, far-future dates).
`PYTHONPATH=.:lab python -m pytest -q lab/test_evidence_integration.py` runs nine checks through the
candidate's own `Scope`, `Source`, `choose_ref`, `answer` and `query`: same file name in two
libraries, three independent originals in one library, removal and reopen, page citations under
live permission, a summary line never being evidence, technical revision as identity only, and an
outage raising where missing evidence returns `insufficient`. A test double stands in for resolve;
PostgreSQL and LightRAG paths are not exercised here.

`python -m pytest -q lab/test_evidence_gaps.py` is expected to FAIL until the interfaces exist. Each
failure is the evidence for one missing behaviour: conditional exceptions decided by the case,
publication and validity dates on a source, the time of a question, two originals with one
file name in one library, and a derivative left without its source being reported. It is not part of `tests/test_lab.py`.

Graph path of #60, in the graph environment, from `lab`:
`PYTHONPATH=..:. python -m unittest test_light test_network test_graph_withdrawal` (7 tests) covers
two independent relations in one graph: a removed library leaves no path or source on the stale
graph and after a restart, a rebuild for the smaller membership imports nothing of the removed
original (no node, no edge), readmission restores a path only where the edge exists, and a failing
graph lookup raises instead of answering empty. `PYTHONPATH=..:. python -m unittest test_graph_scope` (6 tests) checks that each relation is confirmed on its own: with east out, Aster returns no path, no source and no Birch, while Cedar drains to Dahlia still traces to north and south; the same after a restart and after a rebuild; an edge whose stored provenance is not the verified original of its first member is refused; a member whose current original is unknown closes the relations that could touch it.
is expected to FAIL: `compare` returns nothing for every subject as soon as any member library is
out, so an unaffected relation is closed too, until the graph is rebuilt.

## Revocation persistence for #71

`PYTHONPATH=.:lab python -m pytest -q lab/test_revocation.py` (also collected by
`tests/test_lab.py`). `Scope` keeps a `.revoked` record next to the saved list. A removal is refused
at once, its intent is appended and flushed first, and only then is the list replaced. A failed or
interrupted replacement therefore cannot bring the library back after a restart: opening the scope
applies the record and rewrites the list when storage answers (`pending_revocations` names what is
still unwritten). When nothing can be written the error says the removal holds only in this process.
Saved content that is not a list of names admits no one; content that cannot be parsed refuses to
open. Re-adding a removed library goes through the existing approved path and withdraws its record.

## Two originals with one file name in one library

`PYTHONPATH=.:lab python -m pytest -q lab/test_same_name.py` (collected by `tests/test_lab.py`) and,
in the graph environment, `PYTHONPATH=..:. python -m unittest test_same_name_graph`. The lab
identity of an original is now its library, file name and content digest. Before, it was the
library and file name only, so a second upload under one name replaced the first. The reference
contract is unchanged; identifiers computed before this change no longer match, which matters only
for references stored outside a single run (there are none in the lab). A revision number is still
carried by each reference and checked there, never used as validity. `ingest` and `compare` accept
several originals for one member library.

Subject isolation on the graph path, in the graph environment:
`PYTHONPATH=..:. python -m unittest test_subject_isolation` (4 tests). Two scopes share one graph
and one snapshot. After one scope loses a library, the same question is closed under that scope
and answered in full under the other, across repeated alternating calls, after each scope is
reopened from its saved list, and on a graph rebuilt for either membership. An earlier result
cannot be used where the access is gone. Either side of a relation is the only support of that
side; losing it closes that relation and leaves the unrelated one. The graph path keeps no state
between calls, so there is no warm cache across calls to test.

## Approved network view

Use the application service in publication.py for a persistent shared network.
The earlier Scope remains the file-based single-writer experiment. Federation is
constructed by a trusted host for one network and subject. Its callbacks supply
current authority, complete live originals, and the durable revision of **all**
publishable changes including wiki and relationship edits. The revision provider
must return no revision when owner sharing is withdrawn or unverifiable.
These are isolated test authorities. No identity or role is taken from query input.

Initialize a dedicated schema once. Propose a library snapshot, review its digest
and revision in the host, and approve it as a network admin or owner. An identical
approval is idempotent. A subsequent membership removal invalidates the proposal.
A changed source or revision is invisible until newly approved. Query through
Federation.query to filter requested libraries and revalidate after graph access.
A stale view can deny an otherwise valid request, so obtain a new view for each
query. No personal source is stored in the network membership tables.

For the live test set NETWORK_TEST_DSN to a disposable local PostgreSQL database
named network_test on 127.0.0.1 with permission to create a schema. Install the
project test and graph dependencies, then run from the checkout root

```sh
PYTHONPATH=.:lab:tests python -m pytest -q lab/test_publication.py
```

The test owns one random schema per case. The synthetic LightRAG store is separate
and temporary. This does not implement index erasure, remote authentication or an
approval UI. The service refuses access through the registered query path.

## Comparing keyword hits with a verified two-edge graph

The application entry point is `venue_lookup.compare_served`. The trusted host supplies
the Federation, original HTTP reader and a Locator per approved member. The sample uses
one approved relationship line per library and one explicit shared venue identifier.
The two libraries and the nonmember use the same filename. The nonmember has a false
park for the same identifier. No natural-language relation extraction is assumed.

```text
Aurora --venue [A / guide.md / line 3]--> Cedar --park [B / guide.md / line 3]--> Delta
```

| Scope | QMD query Aurora | LightRAG and source verification |
|---|---|---|
| A and B | A rank 1, B no hit | Delta and two separately resolved references |
| A only | A rank 1 | No park or B reference |
| B withdrawn | May retain A | Insufficient, no prior answer |
| B unavailable | Partial | Service failure, no prior answer |

The query runs both methods in one request. It reads each line over F22 and
uses temporary LightRAG storage with the existing deterministic embedding.
It resolves the evidence again after traversal and rejects changes in network
version, permissions, ID, revision, line range, digest or text. The graph
directory is discarded on exit. This rebuilds a bounded view on demand, with
no persistent shared graph, remote model, original-file copy or incremental
index synchronization. The host must bind credentials and approvals.

In a disposable combined checkout including the source lifecycle service,
set the existing PostgreSQL test and QMD variables and NETWORK_TEST_DSN as
above. The test relies on the sibling service's withdrawal fixture.

```sh
cp lab/served_venue.py tests/test_served_venue.py
PYTHONPATH=.:lab:tests python -B -m pytest -q -s tests/test_served_venue.py
```

The VENUE record includes the keyword ranks by visible library, ordered path,
references, status and elapsed time. Tests also change a digest, simulate a
source outage and remove and reapprove the second library during final resolution.
