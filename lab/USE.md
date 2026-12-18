# Single-owner library client

The private CLI uses the existing library API with real PostgreSQL, QMD and F22 resolution. Only trusted small synthetic documents are in scope. The local owner is trusted, the HTTP backend must be private, and the lab is unsuitable for shared networks. The CLI does not change the default OpenCode runtime or API. Point it at the running loopback API using the same Python environment as the library. Include the lab graph and Office requirements for optional paths.

```bash
lore() {
    python3 -B lab/lore.py --home "$HOME/lore-local" --port 17892 "$@"
}
lore new Manual
printf '# Hours\nThe exhibition closes at 17:45 on Friday.\n' > hours.md
lore add Manual hours.md
lore sources Manual
lore find Manual exhibition
```

The client stores aliases in a private local database. UUIDs work directly. The add command takes UTF-8 text with one short fact per line, up to 100 non-heading facts and one MiB. It submits the original and exact line statements, writes a derived page with citations and confirms indexing. A byte-level verification is not confirmation of the author's identity or of the claim's truth. The add response gives the article and source IDs. A failed wiki write can leave a saved original. Recheck sources and retry the same content. Distinct publications may have the same filename. Validity requires explicit dates and basis. Newer timestamps alone do not supersede other facts.

```bash
lore --valid-from 2024-01-01 --basis Notice add Manual general.md
lore --valid-from 2024-04-01 --basis Notice add Manual exception.md
lore provenance Manual SOURCE_UUID
lore rule Manual Beacon GENERAL_UUID EXCEPTION_UUID 2024-04-04 unknown
lore edit Manual ARTICLE.md revised.md
lore edits Manual
lore withdraw Manual SOURCE_UUID
lore index Manual
```

A directed edit targets an existing page, uses the observed revision and records old and new hashes without persisting the instruction. A pending audit row after interruption requires checking the page. Only explicit add and document commands submit sources. Withdrawal revokes access through the source API and cleans the generated article. It does not guarantee physical deletion of other local files, saved snapshots or backups. Keep these under the owner's control.

The optional extractive answer path requires the host's local model callback exposed as desk.infer on PYTHONPATH and the pinned GGUF supplied via --model. Use `ask Manual exhibition 'When does it close?'`. The model ranks up to six candidate lines. Only a rechecked original quote can be returned. This is a bounded reader, not proof that an arbitrary natural-language inference is correct. For rule queries, explicitly identify the general and exception sources and use a term present in both evidence lines. The last argument can be true, false, unknown or a case for local model interpretation. An in-force exception with unknown applicability requires clarification.

## Documents

Use `inspect FILE` for a transient parser report and `document Manual FILE` for explicit import of a trusted synthetic file. This command stores private original bytes by hash, keeps a location map and publishes a separate Markdown derivative. Only short, supported, nonblank single-line fragments can be published this way. The find and ask commands reopen the original and check its location before returning an extracted hit. PDF text pages, Word paragraphs, spreadsheet cells and simple HTML or JSON examples are supported within parser limits. No OCR. Never parse untrusted documents in this process.

The optional `fetch URL` command takes only explicitly supplied anonymous public HTTP or HTTPS URLs with default ports and no query string. It checks addresses on each hop, pins the connection, bounds time and size, and stores inert snapshot bytes and an acquisition receipt locally. It never publishes or parses a downloaded document automatically. Transport tests inject HTTP and DNS fixtures. They do not certify arbitrary Internet content, a browser, logged-in access or a hostile-file sandbox.

## Scoped graph

The integrated host supplies a dedicated private PostgreSQL database through network.json beside the CLI home, using a dsn property. It must never point to the library database. To reproduce the bounded relation example, create A and B and add a file named guide.md to each. Put `Nova 的场地编号是 Maple。` on line 1 in A and `Maple 所在园区是 North。` on line 1 in B.

```bash
lore network propose A SOURCE_UUID_A 1
lore network approve A DIGEST_A
lore network propose B SOURCE_UUID_B 1
lore network approve B DIGEST_B
lore network show
lore network ask '展览 Nova 所在的园区是什么？'
lore network ask '展览 Nova 所在的园区是什么？' A
lore network remove B
```

This client binds one approved relationship per library to the exact source plus library revision. Changes can temporarily hide the affected library until reapproval. It does not silently widen scope. PostgreSQL holds the publication state. LightRAG rebuilds an ephemeral projection of the authorized verified lines with deterministic embeddings. QMD keyword ranks, path and source positions are reported together. Rebuilding trades speed for isolation. This is not continuous ingestion, a persistent graph or a multi-user access service. To verify, run the existing lab tests, the served split and venue tests with the dedicated test fixtures, and the commands above after restart.

## Effective dates

Current find, ask, and network reads consult live provenance before accepting each resolved fact. The business day is UTC+08. A declared start is inclusive. A declared end is exclusive. Unknown bounds are open. Publication and ingestion timestamps are not validity dates. Explicit `--as-of YYYY-MM-DD find LIB TERM` can read a historical or future document under that date. The current graph excludes out-of-period contributions, including across restart. Current network proposals also require active evidence. A rule question supplies its own date.

## Temporary questions, corrections and personal sources

Use trusted UTF-8 synthetic material. A temporary question can select one of up to six short lines, or abstain. It does not submit material to the library. Only explicit operations can add a note or save an original. Use the Markdown filename returned in the article field of add.

```bash
lore consult note.md 'What time does Orchid start?'
lore annotate Manual ARTICLE.md note.md
lore article Manual ARTICLE.md
lore edits Manual
lore --origin "Unconfirmed announcement" remember Manual note.md
```

An owner note is appended and labelled unverified. Repeating the same final annotation has no effect. A note is not a verified original. The full edit command replaces a page. Re-uploading an original after an edit will not overwrite the corrected page. Remember uses the existing statement verifier, records personal provision as user-supplied scope and marks the claimed origin unverified. Publisher and scope overrides are not accepted for this command.

## Searching two approved libraries

Each library has one active sharing mode. Use all to include its current Wiki and corpus revisions in keyword search. This is a distinct approval from a single curated venue line. A pending replacement alone does not turn off a still-valid approval.

```bash
lore network propose Bulletin all
lore network approve Bulletin DIGEST_A
lore network propose Report all
lore network approve Report DIGEST_B
lore network search Zephyr Bulletin Report
lore network search Zephyr Bulletin
lore network remove Report
```

Search returns at most one verified literal match per selected whole-library approval. Each hit is checked against the live original, applicable dates and membership. An edit or intake suspends the entire affected snapshot until a fresh proposal is approved. Removal does not delete personal content. This is an owner-controlled local application, not a multi-user entitlement service.
