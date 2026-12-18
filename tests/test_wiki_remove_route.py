"""LL #58: the direct Wiki routes call ``change_wiki`` with its full keyword signature.

A synthetic stand-in for the knowledge service is bound to the real signature, so a route that
omits a required keyword fails here with the same 500 it produces when served. The stand-in keeps
articles in memory; it does not run QMD or PostgreSQL. The real-service check stays in
``test_personal_lifecycle_baseline.py``.
"""

import ast
import inspect
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.requests import Request
from fastapi.testclient import TestClient

from lore_library import knowledge_api
from lore_library.knowledge.service import KnowledgeService, validate_wiki_mutation_precondition
from lore_library.problems import Problem

LIBRARY = "00000000-0000-0000-0000-000000005801"
ROOT = f"/v1/libraries/{LIBRARY}"
NOTE = "# Personal Note\n\nRemember quarterly calibration limit alpha-seven.\n"
PEER = "# Peer\n\nKeep the observatory key in the blue drawer.\n"
REAL = inspect.signature(KnowledgeService.change_wiki)


class StandIn:
    """Synthetic knowledge service: the real keyword signature, in-memory articles and revision."""

    def __init__(self):
        self.articles = {}
        self.revision = 0
        self.calls = []

    def state(self):
        return {
            "knowledge_revision": self.revision,
            "freshness": "no_wiki" if not self.articles else "fresh",
            "article_count": len(self.articles),
        }

    def knowledge_state(self, library_id):
        return self.state()

    def search(self, library_id, query, top_k=5):
        if not self.articles:
            raise Problem("index-missing")  # an empty Wiki has no index to search (IDX-02)
        return {
            "query": query,
            "engine": "qmd",
            "mode": "bm25",
            "hits": [{"document": {"filename": n}} for n in self.articles if query in self.articles[n]],
        }

    def change_wiki(self, library_id, **route_arguments):
        bound = REAL.bind(self, library_id, **route_arguments)  # TypeError when a keyword is missing
        bound.apply_defaults()
        change = dict(bound.arguments)
        self.calls.append(route_arguments)
        upserts, deletes = change["upserts"], change["deletes"]
        validate_wiki_mutation_precondition(change["if_match"], self.revision, is_delete=change["is_delete"])
        if any(name not in self.articles for name in deletes):
            raise Problem("wiki-not-found")
        changed = False
        for name in deletes:
            del self.articles[name]
            changed = True
        for name, content in upserts.items():
            if self.articles.get(name) != content:
                self.articles[name] = content
                changed = True
        if changed:
            self.revision += 1
        index = {"current": True, "files_indexed": len(self.articles)} if self.articles else None
        return self.state(), index, None


@pytest.fixture
def served():
    service = StandIn()
    app = FastAPI(redoc_url=None, redirect_slashes=False)

    @app.exception_handler(Problem)
    async def public_problem(request: Request, exc):
        return exc.response()

    @app.middleware("http")
    async def internal_problem(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception:
            return Problem("internal-error").response()

    app.state.knowledge = service  # the routes read the service from the application state
    knowledge_api.register(app, repository=lambda: None, knowledge=lambda: service, store=lambda: None)
    return service, TestClient(app)


def put(client, name, content, etag):
    return client.put(
        f"{ROOT}/wiki/{name}",
        content=content.encode(),
        headers={"content-type": "text/markdown", "if-match": etag},
    )


def test_removing_the_last_article_returns_the_new_revision_and_no_index(served):
    service, client = served
    assert put(client, "01-personal-note.md", NOTE, '"0"').status_code == 200
    assert client.post(f"{ROOT}/search", json={"query": "alpha-seven"}).status_code == 200

    removed = client.delete(f"{ROOT}/wiki/01-personal-note.md", headers={"if-match": '"1"'})
    assert removed.status_code == 200, removed.text
    assert removed.headers["etag"] == '"2"'
    assert removed.json() == {
        "state": {"knowledge_revision": 2, "freshness": "no_wiki", "article_count": 0},
        "index_current": False,
        "index_error": None,
    }

    assert client.post(f"{ROOT}/search", json={"query": "alpha-seven"}).status_code == 409  # no ghost hit


def test_removal_passes_the_full_change_set(served):
    service, client = served
    put(client, "01-personal-note.md", NOTE, '"0"')
    client.delete(f"{ROOT}/wiki/01-personal-note.md", headers={"if-match": '"1"'})
    assert service.calls[-1] == {
        "upserts": {},
        "deletes": ["01-personal-note.md"],
        "if_match": '"1"',
        "is_delete": True,
    }


def test_if_match_is_still_checked_for_removal(served):
    service, client = served
    put(client, "01-personal-note.md", NOTE, '"0"')
    stale = client.delete(f"{ROOT}/wiki/01-personal-note.md", headers={"if-match": '"9"'})
    assert stale.status_code == 412
    assert service.articles  # nothing was removed
    assert service.revision == 1


def test_removing_one_of_several_articles_keeps_the_others_searchable(served):
    service, client = served
    put(client, "01-personal-note.md", NOTE, '"0"')
    put(client, "02-peer.md", PEER, '"1"')
    removed = client.delete(f"{ROOT}/wiki/01-personal-note.md", headers={"if-match": '"2"'})
    assert removed.status_code == 200 and removed.json()["state"]["knowledge_revision"] == 3
    assert removed.json()["index_current"] is True
    hits = client.post(f"{ROOT}/search", json={"query": "blue drawer"}).json()["hits"]
    assert [hit["document"]["filename"] for hit in hits] == ["02-peer.md"]
    assert client.post(f"{ROOT}/search", json={"query": "alpha-seven"}).json()["hits"] == []


def test_removing_an_absent_article_is_not_found_and_keeps_the_revision(served):
    service, client = served
    put(client, "01-personal-note.md", NOTE, '"0"')
    absent = client.delete(f"{ROOT}/wiki/02-absent.md", headers={"if-match": '"1"'})
    assert absent.status_code == 404
    assert service.revision == 1 and service.articles


def test_every_route_call_passes_each_required_keyword():
    """Each route hands ``change_wiki`` to the thread pool, so look at the enclosing call's keywords."""
    source = Path(knowledge_api.__file__).read_text(encoding="utf-8")
    required = {
        name
        for name, parameter in REAL.parameters.items()
        if parameter.kind is parameter.KEYWORD_ONLY and parameter.default is parameter.empty
    }
    calls = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and any(
            isinstance(arg, ast.Attribute) and arg.attr == "change_wiki"
            for arg in [*node.args, *node.keywords]
        )
    ]
    assert len(calls) == 3  # batch change, replace and remove
    for call in calls:
        passed = {keyword.arg for keyword in call.keywords}
        assert required <= passed, f"change_wiki call at line {call.lineno} omits {required - passed}"
