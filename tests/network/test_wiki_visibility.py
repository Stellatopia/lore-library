"""Isolation of pending and rejected Wiki candidates, and of an old version whose source expired.

Real ``files`` storage and a temporary PostgreSQL database, a local QMD stand-in that searches
the files of the collection it registered, and local LightRAG / model stand-ins. Synthetic data
only. One candidate marker and one old-version marker let every read, prompt, index and rebuild
be checked for the marker itself instead of only for the final answer.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient
from test_admission import CompileScript, attach_network, created_library
from test_admission import network_db as network_db
from test_rebuild import TEST_KEY, FakeLightRAG

from lore_library import files_api, files_ask, files_compile, frontmatter
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.files_relations import relations_bytes
from lore_library.knowledge.llm import ModelResponse
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkService

OLD = "OLD539UNIQUE"
CAND = "CAND539UNIQUE"
SECOND = "SECOND539UNIQUE"
QUOTE = "alpha1 appears here."
SOURCE_BODY = b"# First\n\nalpha1 appears here.\n"
DAY = date(2026, 12, 24)
LATER = date(2026, 12, 25)
ARTICLE = "wiki/references/old.md"
SLUG = "old"


class DirectoryQmd:
    """QMD stand-in whose search reads the files under the registered collection path.

    So a marker found by search is in a file the collection actually points at, and a candidate
    stored outside the library is absent from QMD as well as from the search route.
    """

    def __init__(self):
        self.registered = {}
        self.searches = []

    def __call__(self, *args):
        if args[:2] == ("collection", "list"):
            return 0, ""
        if args[:2] == ("collection", "show"):
            path = self.registered.get(args[2])
            if path is None:
                return 1, "no such collection"
            return 0, f"collection {args[2]}\n  Path: {path}\n"
        if args[:2] == ("collection", "add"):
            self.registered[args[4]] = args[2]
            return 0, ""
        if args[:2] == ("collection", "remove"):
            self.registered.pop(args[2], None)
            return 0, ""
        if args[0] == "update":
            return 0, ""
        if args[0] == "search":
            assert args[7] == "--"
            collection, top_k, query = args[2], int(args[4]), args[8]
            self.searches.append((collection, query))
            return 0, json.dumps(self._search(collection, query, top_k))
        return 0, ""

    def _search(self, collection, query, top_k):
        root = self.registered.get(collection)
        if root is None:
            return []
        hits = []
        for path in sorted(Path(root).rglob("*.md")):
            lines = path.read_text(encoding="utf-8").splitlines()
            for number, line in enumerate(lines, 1):
                if query in line:
                    relative = path.relative_to(root).as_posix()
                    hits.append(
                        {
                            "file": f"qmd://{collection}/{relative}",
                            "line": number,
                            "score": 1,
                            "title": path.stem,
                            "snippet": f"@@ -{number},1 @@ (0 before, 0 after)\n{line}",
                        }
                    )
                    break
        return hits[:top_k]

    def indexed_text(self):
        """The text of every file the registered collections hold now."""
        texts = []
        for root in self.registered.values():
            texts.extend(
                path.read_text(encoding="utf-8", errors="ignore")
                for path in Path(root).rglob("*")
                if path.is_file()
            )
        return "\n".join(texts)


class AskModel:
    """A scripted answer model that keeps every prompt it receives."""

    def __init__(self, answer="旧版 OLD539UNIQUE。[E1]"):
        self.answer = answer
        self.prompts = []

    def complete(self, request):
        self.prompts.append({"label": request.label, "prompt": request.prompt})
        return ModelResponse(
            text=json.dumps(
                {"status": "answered", "answer": self.answer, "missing": None}, ensure_ascii=False
            ),
            usage={"input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0, "cached_tokens": None},
            record={"label": request.label, "outcome": "ok"},
        )


def article_text(source_path, title, marker):
    fields = {
        "title": title,
        "category": "reference",
        "sources": [source_path],
        "summary": f"合成摘要 {marker}",
        "tags": ["synthetic-539"],
        "updated": DAY.isoformat(),
        "lore_relations": [
            {
                "subject": "node-a",
                "subject_type": "token",
                "verb": "appears-in",
                "object": "record-one",
                "object_type": "document",
                "evidence": "k1",
            }
        ],
    }
    lines = [
        f"# {title}",
        "",
        f"正文 {marker}。[^k1]",
        "",
        "## Sources",
        "",
        f"- [记录](../../{source_path})",
    ]
    citation = f'[^k1]: "{QUOTE}" — [记录](../../{source_path}#L3)\n'
    return f"---\n{frontmatter.dump(fields)}\n---\n\n" + "\n".join(lines) + "\n\n" + citation


def compile_plan(source_path):
    return json.dumps(
        {
            "articles": [
                {
                    "slug": SLUG,
                    "action": "update",
                    "title": "旧版",
                    "category": "reference",
                    "sources": [source_path],
                    "reason": "待审更新",
                }
            ],
            "drop": [],
            "not_covered": [],
        },
        ensure_ascii=False,
    )


def compile_write(source_path, marker=CAND):
    return json.dumps(
        {
            "title": "旧版",
            "summary": f"合成摘要 {marker}",
            "body": f"正文 {marker}。[^k1]",
            "citations": [{"key": "k1", "path": source_path, "start_line": 3, "end_line": 3, "quote": QUOTE}],
            "tags": ["synthetic-539"],
            "aliases": [],
            "confidence": "high",
            "volatility": "cold",
            "see_also": [],
            "source_notes": [],
            "relations": [
                {
                    "subject": "node-a",
                    "subject_type": "token",
                    "verb": "appears-in",
                    "object": "record-one",
                    "object_type": "document",
                    "evidence": ["k1"],
                }
            ],
        },
        ensure_ascii=False,
    )


@contextmanager
def world(tmp_path, monkeypatch, database):
    monkeypatch.setattr(files_api, "today", lambda: DAY)
    monkeypatch.setattr(files_ask, "today", lambda: DAY)
    monkeypatch.setattr(files_compile, "today", lambda: DAY)
    monkeypatch.setattr("lore_library.network.service.today", lambda: DAY)
    monkeypatch.setattr("lore_library.clock.today", lambda: DAY)
    qmd = DirectoryQmd()
    model = CompileScript({})
    database.migrate()
    root, runtime = tmp_path / "libraries", tmp_path / "runtime"
    root.mkdir()
    with TestClient(
        create_app(storage=FILES, library_root=root, runtime_dir=runtime, qmd=qmd, model=model),
        base_url="http://127.0.0.1",
    ) as client:
        service = attach_network(client, database)
        yield client, service, qmd, model, runtime


def seed(client, service, source_path, *, valid_until=None):
    a, b = [service.create_network(name)["id"] for name in ("alpha", "beta")]
    key = created_library(client, "personal")["id"]
    parameters = {"filename": "first.md"}
    if valid_until is not None:
        parameters["valid_until"] = valid_until
    response = client.post(
        f"/v1/libraries/{key}/sources",
        params=parameters,
        content=SOURCE_BODY,
        headers={"content-type": "application/octet-stream"},
    )
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["path"] == "raw/articles/2026-12-24-first.md"
    library = service.libraries.get(key)
    changes = {ARTICLE: article_text(source["path"], "旧版", OLD).encode("utf-8")}
    changes["lore/relations.jsonl"] = relations_bytes(library, changes)
    library.apply(changes, "compile", "fixture: the published old version")
    for member in (a, b):
        assert service.select_library(member, key)["first"] is True
    assert service.source_approval(key, source["id"], source["version"])["effective"]
    return a, b, key, source, library


def compile_candidate(client, model, key, source_path, marker=CAND):
    model.replies = {"plan": compile_plan(source_path), "write:old": compile_write(source_path, marker)}
    report = client.post(f"/v1/libraries/{key}/wiki/generate", json={"scope": "all"}).json()
    assert report["status"] == "completed" and report["published"] is False, report
    assert report["change_id"]
    return report["change_id"]


def search(client, key, query):
    response = client.post(f"/v1/libraries/{key}/search", json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()


def replied(body):
    """The answer content without echoing the question the caller sent."""
    if isinstance(body, str):
        body = json.loads(body)
    return json.dumps(
        {key: value for key, value in body.items() if key not in ("question", "query", "queries")},
        ensure_ascii=False,
    )


def build_index(client, database, key):
    fake = FakeLightRAG().start()
    try:
        service = NetworkService(database.runtime_dsn, client.app.state.libraries)
        network = service.create_network("rebuild-net")["id"]
        service.select_library(network, key)
        lightrag = LightRAGClient(fake.url, api_key=TEST_KEY, timeout=5, poll_timeout=10, poll_interval=0.01)
        index = NetworkIndexService(database.runtime_dsn, client.app.state.libraries, lightrag)
        report = index.rebuild(network)
        assert report["status"] == "succeeded", report
        return fake, network, index, lightrag, index.status(network)["documents"]
    except BaseException:
        fake.close()
        raise


def script_wiki_query(fake, document):
    content = fake.docs[document["document_id"]]["text"]
    content = content[:-1] if content.endswith("\n") else content
    chunk_id = f"{document['document_id']}-chunk-000"
    fake.script_query(
        {
            "chunks": [
                {
                    "chunk_id": chunk_id,
                    "content": content,
                    "file_path": document["file_source"],
                    "reference_id": "1",
                }
            ],
            "references": [{"reference_id": "1", "file_path": document["file_source"]}],
            "entities": [],
            "relationships": [],
        }
    )


def test_pending_and_rejected_wiki_stay_out_of_every_read_and_rebuild_surface(
    tmp_path, monkeypatch, network_db
):
    with world(tmp_path, monkeypatch, network_db) as (client, service, qmd, model, runtime):
        a, b, key, source_record, library = seed(client, service, "raw/articles/2026-12-24-first.md")
        change = compile_candidate(client, model, key, source_record["path"])
        service.approve_wiki(a, key, change, runtime_dir=runtime)
        progress = service.wiki_vote_progress(key, change, runtime_dir=runtime)
        assert progress["status"] == "pending" and progress["approved"] == [a] and progress["waiting"] == [b]

        # The management preview is the one surface that shows the pending candidate.
        preview = client.get(f"/page/libraries/{key}/wiki-changes/{change}", params={"path": ARTICLE})
        assert preview.status_code == 200 and CAND in preview.text
        page = client.get(f"/page/networks/{a}")
        assert page.status_code == 200 and change in page.text and "alpha：已批准" in page.text
        assert "beta：待批" in page.text

        # Formal files, listings and relations hold the old version only.
        assert OLD in (library.path / ARTICLE).read_text(encoding="utf-8")
        assert all(
            CAND not in path.read_text(encoding="utf-8", errors="ignore")
            for path in library.path.rglob("*")
            if path.is_file()
        )
        listing = client.get(f"/v1/libraries/{key}/wiki").text
        assert CAND not in listing
        detail = client.get(f"/v1/libraries/{key}/wiki/old.md")
        assert detail.status_code == 200 and CAND not in detail.text
        formal_view = client.get(f"/page/libraries/{key}/view", params={"path": ARTICLE})
        assert formal_view.status_code == 200 and CAND not in formal_view.text
        assert CAND not in client.get(f"/v1/libraries/{key}/relations").text

        # QMD points at the library wiki directory only and holds no candidate marker.
        old_hits = search(client, key, OLD)
        assert old_hits["fallback"] is False and len(old_hits["hits"]) == 1
        assert old_hits["hits"][0]["layer"] == "wiki"
        assert old_hits["hits"][0]["source_refs"][0]["path"] == source_record["path"]
        assert OLD in json.dumps(old_hits, ensure_ascii=False)
        assert CAND not in json.dumps(old_hits, ensure_ascii=False)
        combo = next(iter(qmd.registered))
        assert qmd.registered[combo] == str((library.path / "wiki").resolve())
        assert OLD in qmd.indexed_text() and CAND not in qmd.indexed_text()
        pending_hits = search(client, key, CAND)
        assert pending_hits["hits"] == [] and CAND not in replied(pending_hits)

        # A personal ask reaches the remaining old version and never the pending candidate.
        ask = AskModel()
        client.app.state.model = ask
        answered = client.post(f"/v1/libraries/{key}/ask", json={"question": OLD})
        assert answered.status_code == 200, answered.text
        assert answered.json()["grounding_status"] == "grounded", answered.json()
        assert OLD in ask.prompts[-1]["prompt"] and CAND not in ask.prompts[-1]["prompt"]
        before = len(ask.prompts)
        unanswered = client.post(f"/v1/libraries/{key}/ask", json={"question": CAND})
        assert unanswered.status_code == 200
        assert unanswered.json()["grounding_status"] == "insufficient_evidence"
        assert len(ask.prompts) == before and CAND not in replied(unanswered.text)
        client.app.state.model = model

        # A second compile of the same proposal uses the formal old version, not the candidate.
        model.prompts.clear()
        again = compile_candidate(client, model, key, source_record["path"])
        assert again == change
        assert all(CAND not in prompt for prompt in model.prompts.values())
        assert OLD in model.prompts["write:old"]

        # The network rebuild indexes the old published version only.
        fake, network, index, lightrag, documents = build_index(client, network_db, key)
        try:
            assert {doc["kind"] for doc in documents} >= {"raw", "wiki", "relations"}
            wiki_doc = next(doc for doc in documents if doc["kind"] == "wiki")
            assert OLD in fake.docs[wiki_doc["document_id"]]["text"]
            assert all(CAND not in doc["text"] for doc in fake.docs.values())

            query_model = AskModel()
            query = NetworkQueryService(
                network_db.runtime_dsn, client.app.state.libraries, lightrag, model=query_model
            )
            script_wiki_query(fake, wiki_doc)
            result = query.ask(network, OLD, today=DAY)
            assert result["grounding_status"] == "grounded", result
            assert result["references"] and result["references"][0]["path"] == source_record["path"]
            assert OLD in query_model.prompts[-1]["prompt"]
            assert CAND not in query_model.prompts[-1]["prompt"]
            rejected_question = query.ask(network, CAND, today=DAY)
            assert rejected_question["grounding_status"] == "insufficient_evidence"
            assert CAND not in replied(rejected_question)

            # B rejects the batch: management still previews it with the reason; no read sees it.
            refused = service.reject_wiki(b, key, change, "合成拒绝539", runtime_dir=runtime)
            assert refused["status"] == "rejected" and refused["reason"] == "合成拒绝539"
            preview = client.get(f"/page/libraries/{key}/wiki-changes/{change}", params={"path": ARTICLE})
            assert preview.status_code == 200 and CAND in preview.text and "合成拒绝539" in preview.text
            assert CAND not in replied(search(client, key, CAND))
            assert OLD in (library.path / ARTICLE).read_text(encoding="utf-8")
            assert CAND not in (library.path / ARTICLE).read_text(encoding="utf-8")
            relations_text = client.get(f"/v1/libraries/{key}/relations").text
            assert "合成拒绝539" not in relations_text and CAND not in relations_text
            assert all(
                CAND not in path.read_text(encoding="utf-8", errors="ignore")
                for path in library.path.rglob("*")
                if path.is_file()
            )
            assert CAND not in qmd.indexed_text()
            after_rejection = index.rebuild(network)
            assert after_rejection["status"] == "succeeded", after_rejection
            assert any(OLD in doc["text"] for doc in fake.docs.values())
            assert all(CAND not in doc["text"] for doc in fake.docs.values())
            ask = AskModel()
            client.app.state.model = ask
            second_answer = client.post(f"/v1/libraries/{key}/ask", json={"question": OLD})
            assert second_answer.status_code == 200 and second_answer.json()["grounding_status"] == "grounded"
            assert "合成拒绝539" not in second_answer.text
            assert all(CAND not in item["prompt"] for item in ask.prompts)
            client.app.state.model = model

            # A compile after the rejection still reads only the formal old version.
            model.prompts.clear()
            model.replies = {
                "plan": compile_plan(source_record["path"]),
                "write:old": compile_write(source_record["path"], SECOND),
            }
            revised = client.post(f"/v1/libraries/{key}/wiki/generate", json={"scope": "all"}).json()
            assert revised["status"] == "completed" and revised["change_id"] != change
            assert all(CAND not in prompt and SECOND not in prompt for prompt in model.prompts.values())
            assert SECOND not in replied(search(client, key, SECOND))
            assert SECOND not in (library.path / ARTICLE).read_text(encoding="utf-8")
        finally:
            fake.close()


def test_expired_source_removes_the_old_version_even_while_a_new_version_is_unapproved(
    tmp_path, monkeypatch, network_db
):
    with world(tmp_path, monkeypatch, network_db) as (client, service, _qmd, model, runtime):
        a, _b, key, source, _library = seed(
            client, service, "raw/articles/2026-12-24-first.md", valid_until=DAY.isoformat()
        )
        assert source["valid_until"] == DAY.isoformat()
        before = search(client, key, OLD)
        assert before["hits"] and OLD in json.dumps(before, ensure_ascii=False)
        change = compile_candidate(client, model, key, source["path"])
        service.approve_wiki(a, key, change, runtime_dir=runtime)
        assert service.wiki_vote_progress(key, change, runtime_dir=runtime)["status"] == "pending"
        preview = client.get(f"/page/libraries/{key}/wiki-changes/{change}", params={"path": ARTICLE})
        assert preview.status_code == 200 and CAND in preview.text

        # Build the network while the source is still valid; the published old version is served.
        fake, network, index, lightrag, documents = build_index(client, network_db, key)
        try:
            assert any(OLD in doc["text"] for doc in fake.docs.values())
            assert all(CAND not in doc["text"] for doc in fake.docs.values())
            wiki_doc = next(doc for doc in documents if doc["kind"] == "wiki")
            query_model = AskModel()
            query = NetworkQueryService(
                network_db.runtime_dsn, client.app.state.libraries, lightrag, model=query_model
            )
            script_wiki_query(fake, wiki_doc)
            assert query.ask(network, OLD, today=DAY)["grounding_status"] == "grounded"
            verify = query.graph_verifier(network)
            assert all(verify(doc["file_source"]) for doc in documents if doc["kind"] != "relations")

            # The next day the original is out of its validity window; the new version is pending.
            monkeypatch.setattr(files_api, "today", lambda: LATER)
            monkeypatch.setattr(files_ask, "today", lambda: LATER)
            monkeypatch.setattr(files_compile, "today", lambda: LATER)
            monkeypatch.setattr("lore_library.network.service.today", lambda: LATER)
            monkeypatch.setattr("lore_library.clock.today", lambda: LATER)
            # The old published version is no longer served by personal search, ask or QMD hits.
            expired_hits = search(client, key, OLD)
            assert expired_hits["hits"] == []
            assert OLD not in replied(expired_hits)
            assert service.source_approval(key, source["id"], source["version"]) == {
                "effective": False,
                "network_ids": [],
            }
            ask = AskModel()
            client.app.state.model = ask
            expired_answer = client.post(f"/v1/libraries/{key}/ask", json={"question": OLD})
            assert expired_answer.status_code == 200
            assert expired_answer.json()["grounding_status"] == "insufficient_evidence"
            assert ask.prompts == [] and OLD not in replied(expired_answer.text)
            assert CAND not in replied(expired_answer.text)
            client.app.state.model = model
            # The existing network build no longer verifies, and its query rejects the material.
            verify = query.graph_verifier(network)
            assert not any(verify(doc["file_source"]) for doc in documents if doc["kind"] != "relations")
            query_model = AskModel()
            expired_query = NetworkQueryService(
                network_db.runtime_dsn, client.app.state.libraries, lightrag, model=query_model
            ).ask(network, OLD, today=LATER)
            assert expired_query["grounding_status"] == "insufficient_evidence", expired_query
            assert expired_query["references"] == [] and expired_query["evidence"] == []
            assert expired_query["model_calls"] == 0 and query_model.prompts == []
            assert OLD not in expired_query["answer"] and CAND not in expired_query["answer"]
            assert CAND not in replied(expired_query)
            # A second compile cannot feed the invalid old text to the model, nor reuse the candidate.
            model.prompts.clear()
            model.replies = {
                "plan": json.dumps(
                    {"articles": [], "drop": [{"slug": SLUG, "reason": "来源失效"}], "not_covered": []},
                    ensure_ascii=False,
                )
            }
            report = client.post(f"/v1/libraries/{key}/wiki/generate", json={"scope": "all"}).json()
            assert report["status"] in ("completed", "partial"), report
            assert OLD not in str(model.prompts) and CAND not in str(model.prompts)
            # Rebuilding the network after the source expired feeds neither the old nor the new text.
            after_expiry = index.rebuild(network)
            assert after_expiry["status"] == "succeeded", after_expiry
            assert all(OLD not in doc["text"] and CAND not in doc["text"] for doc in fake.docs.values())
        finally:
            fake.close()
