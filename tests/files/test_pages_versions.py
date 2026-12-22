"""The page forms of the version operations (LL-202): expire, reinstate, validity from the source
page, and the ``*_with`` split of ``files_versions``.

No database, no browser, no real model: the same fixtures as ``test_pages_actions``, whose
``make_client`` and ``post`` are imported from there (the pages answer loopback hosts only).
"""

from contextlib import contextmanager
from urllib.parse import urlencode

import pytest
from fastapi import Request
from test_ask import LEAVE, article, write_article
from test_files_search import upload
from test_pages_actions import make_client, post
from test_wiki_generate import ScriptedModel as CompileModel

from lore_library.files_versions import update_source_validity_with
from lore_library.problems import Problem
from lore_library.runtime_locks import LOCKS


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


# -- the page forms (LL-202 #202) ----------------------------------------------------------------


@contextmanager
def versions_env(tmp_path, monkeypatch):
    """A library with two sources and one article that cites the first."""
    with make_client(tmp_path, monkeypatch, model=CompileModel({})) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        paths, library = two_sources(client, library_id)
        write_article(library, article(paths))
        yield client, library_id, paths, library


def view_path(library_id, path):
    return f"/page/libraries/{library_id}/view?{urlencode({'path': path})}"


def test_source_page_shows_the_forms_for_its_status(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        sid1 = source_id_of(library, paths[1])
        url = view_path(library_id, paths[0])

        page = client.get(url)
        assert page.status_code == 200, page.text
        assert f'action="/page/libraries/{library_id}/sources/{sid0}/expire"' in page.text
        assert f'value="{sid1}"' in page.text
        assert f'value="{sid0}"' not in page.text
        assert f"/sources/{sid0}/reinstate" not in page.text

        marked = client.post(f"/v1/libraries/{library_id}/sources/{sid0}/expire", json={})
        assert marked.status_code == 200, marked.text
        page = client.get(url)
        assert f'action="/page/libraries/{library_id}/sources/{sid0}/reinstate"' in page.text
        assert f'action="/page/libraries/{library_id}/sources/{sid0}/expire"' not in page.text


def test_expire_from_the_page_marks_the_articles(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        response = post(
            client,
            f"/page/libraries/{library_id}/sources/{sid0}/expire",
            data={"valid_until": "2026-06-30", "reason": "换新规定"},
        )
        assert response.status_code == 200, response.text
        assert "已过期" in response.text
        assert "2026-06-30" in response.text
        assert "换新规定" in response.text
        assert "annual-leave.md" in response.text

        said = client.get(f"/v1/libraries/{library_id}/sources/{sid0}").json()
        assert said["status"] == "expired"
        text = library.read_bytes("wiki/references/annual-leave.md").decode("utf-8")
        assert 'lore_needs_recompile: "true"' in text
        page = client.get(view_path(library_id, paths[0]))
        assert "过期" in page.text


def test_supersede_from_the_page_links_the_replacing_source(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        sid1 = source_id_of(library, paths[1])
        response = post(
            client,
            f"/page/libraries/{library_id}/sources/{sid0}/expire",
            data={"replaced_by": sid1, "reason": "被新规定取代"},
        )
        assert response.status_code == 200, response.text
        assert "已被取代" in response.text
        assert "overtime.md" in response.text
        said = client.get(f"/v1/libraries/{library_id}/sources/{sid0}").json()
        assert said["status"] == "superseded"


def test_reinstate_from_the_page(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        expired = client.post(f"/v1/libraries/{library_id}/sources/{sid0}/expire", json={})
        assert expired.status_code == 200, expired.text
        response = post(client, f"/page/libraries/{library_id}/sources/{sid0}/reinstate")
        assert response.status_code == 200, response.text
        assert "已恢复成现行" in response.text
        said = client.get(f"/v1/libraries/{library_id}/sources/{sid0}").json()
        assert said["status"] == "current"


def test_validity_from_the_page_prefills_the_new_values(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        response = post(
            client,
            f"/page/libraries/{library_id}/sources/{sid0}/validity",
            data={"valid_from": "2026-01-01", "valid_until": "2027-06-30", "reason": "顺延一年"},
        )
        assert response.status_code == 200, response.text
        assert "2027-06-30" in response.text

        page = client.get(view_path(library_id, paths[0]))
        assert 'value="2027-06-30"' in page.text

        empty = post(client, f"/page/libraries/{library_id}/sources/{sid0}/validity", data={})
        assert empty.status_code == 422
        assert "invalid-input" in empty.text

        past = post(
            client,
            f"/page/libraries/{library_id}/sources/{sid0}/validity",
            data={"valid_until": "2026-01-01"},
        )
        assert past.status_code == 422
        assert "现行的来源不能已经过了有效期" in past.text


def test_a_bad_date_is_answered_as_an_error_page(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        response = post(
            client,
            f"/page/libraries/{library_id}/sources/{sid0}/validity",
            data={"valid_until": "2026-13-01"},
        )
        assert response.status_code == 422
        assert "invalid-input" in response.text


def test_the_reason_is_escaped_on_the_pages(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        response = post(
            client,
            f"/page/libraries/{library_id}/sources/{sid0}/expire",
            data={"reason": "<script>alert(1)</script>"},
        )
        assert response.status_code == 200, response.text
        assert "<script" not in response.text
        assert "&lt;script&gt;" in response.text
        page = client.get(view_path(library_id, paths[0]))
        assert "<script" not in page.text


def test_the_page_posts_accept_only_the_same_origin(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        cross = client.post(
            f"/page/libraries/{library_id}/sources/{sid0}/expire",
            data={},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert cross.status_code == 403


def test_a_busy_service_is_answered_as_an_error_page(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        assert LOCKS["model"].acquire(blocking=False)
        try:
            busy = post(client, f"/page/libraries/{library_id}/sources/{sid0}/expire", data={})
        finally:
            LOCKS["model"].release()
        assert busy.status_code == 503
        assert "runtime-busy" in busy.text
