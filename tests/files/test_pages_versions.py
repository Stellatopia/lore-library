"""The page forms of the version operations (LL-202): expire, reinstate, validity from the source
page, and the ``*_with`` split of ``files_versions``.

No database, no browser, no real model: the same fixtures as ``test_pages_actions``, whose
``make_client`` and ``post`` are imported from there (the pages answer loopback hosts only).
"""

import pytest
from fastapi import Request
from test_ask import LEAVE, article, write_article
from test_files_search import upload
from test_wiki_generate import ScriptedModel as CompileModel

from files.files_tools import library_root
from test_pages_actions import make_client, post

from lore_library.files_versions import update_source_validity_with
from lore_library.problems import Problem


def two_sources(client, library_id):
    paths = [
        upload(client, library_id, "leave.md", LEAVE),
        upload(client, library_id, "overtime.md", "加班需要部门负责人批准。\n"),
    ]
    library = client.app.state.libraries.get(library_id)
    return paths, library


def source_id_of(library, path):
    return next(record["source_id"] for record in library.sources() if record["path"] == path)


def page_request(app):
    """A request of this service, as ``*_with`` reads ``request.app.state.hooks`` from it."""
    return Request({"type": "http", "app": app})


def test_update_source_validity_with_rejects_an_empty_parsed(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, model=CompileModel({})) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        library_id = made.json()["id"]
        paths, library = two_sources(client, library_id)
        source_id = source_id_of(library, paths[0])
        with pytest.raises(Problem) as caught:
            update_source_validity_with(page_request(client.app), library_id, source_id, library, {})
        assert caught.value.kind == "invalid-input"


def test_update_source_validity_with_changes_the_fields(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, model=CompileModel({})) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        library_id = made.json()["id"]
        paths, library = two_sources(client, library_id)
        source_id = source_id_of(library, paths[0])
        body = update_source_validity_with(
            page_request(client.app),
            library_id,
            source_id,
            library,
            {"valid_until": "2027-06-30", "reason": "换新规定"},
        )
        assert body["source"]["valid_until"] == "2027-06-30"
        assert body["source"]["reason"] == "换新规定"
        assert body["revision"] == library.revision()
