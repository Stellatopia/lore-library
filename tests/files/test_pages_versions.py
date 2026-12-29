"""The page forms of the version operations (LL-202): expire, reinstate, validity from the source
page, and the ``*_with`` split of ``files_versions``.

No database, no browser, no real model: the same fixtures as ``test_pages_actions``, whose
``make_client`` and ``post`` are imported from there (the pages answer loopback hosts only).
"""

import re
from contextlib import contextmanager
from urllib.parse import urlencode

import pytest
from fastapi import Request
from library_tools import git
from test_ask import LEAVE, article, write_article
from test_files_search import upload
from test_pages_actions import SAME, make_client, post
from test_pdf_extract import HELVETICA, pdf, text
from test_versions_remove import article_text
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


class NoLibraries:
    """A library store that knows none: a route asking for one gets ``None``."""

    def get(self, library_id):
        return None

    def close(self):
        pass


def test_the_version_actions_answer_a_missing_library_as_404(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, model=CompileModel({}), libraries=NoLibraries()) as client:
        for action in ("expire", "reinstate", "validity"):
            response = post(
                client,
                f"/page/libraries/missing/sources/missing/{action}",
                data={"valid_until": "2027-01-01", "reason": "坏链接"},
            )
            assert response.status_code == 404, (action, response.text)
            assert "状态码：404" in response.text and "library-not-found" in response.text


# -- removing a source from the pages (LL-207) ---------------------------------------------------


def remove_url(library_id, source_id):
    return f"/page/libraries/{library_id}/sources/{source_id}/remove"


def ids_of(library):
    return {record["source_id"] for record in library.sources()}


def confirm_form(page):
    """The confirm form of the removal page as a browser reads it: method, action and fields."""
    found = re.search(r'<form method="([^"]+)" action="([^"]*)"[^>]*>(.*?)</form>', page, re.S)
    assert found, page
    method, action, inner = found.groups()
    fields = {}
    for tag in re.findall(r"<input\b[^>]*>", inner):
        name = re.search(r'name="([^"]+)"', tag)
        if name:
            value = re.search(r'value="([^"]*)"', tag)
            fields[name.group(1)] = value.group(1) if value else ""
    return method, action, fields


def cancel_href(page):
    found = re.search(r'<a[^>]*href="([^"]*)"[^>]*>不删，回去</a>', page)
    assert found, page
    return found.group(1)


def test_the_source_page_only_links_the_remove_confirm_page(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        page = client.get(view_path(library_id, paths[0]))
        assert page.status_code == 200, page.text
        assert "删除这份来源" in page.text
        assert f'href="/page/libraries/{library_id}/sources/{sid0}/remove"' in page.text
        # the deletion goes through its own confirm page: no form posts to it from the source page
        assert f'action="/page/libraries/{library_id}/sources/{sid0}/remove"' not in page.text


def test_the_remove_confirm_page_says_what_it_does(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        response = client.get(remove_url(library_id, sid0))
        assert response.status_code == 200, response.text
        assert "删除这份来源" in response.text
        assert "撤不回" in response.text
        assert 'name="confirm"' in response.text
        assert 'name="reason"' in response.text
        # the article that cites the source is named, with a link to it
        article_path = "wiki/references/annual-leave.md"
        assert article_path in response.text
        assert f'href="{view_path(library_id, article_path)}"' in response.text


def test_the_remove_confirm_page_names_the_pdf_sidefiles(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        data = pdf(text((72, HELVETICA, ["年度报告", "第一页"])), text((72, HELVETICA, ["第二页"])))
        made = client.post(
            f"/v1/libraries/{library_id}/sources",
            params={"filename": "report.pdf"},
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert made.status_code == 201, made.text
        pdf_sid = made.json()["id"]
        response = client.get(remove_url(library_id, pdf_sid))
        assert response.status_code == 200, response.text
        assert "原件和位置表" in response.text


def test_removing_needs_the_confirmation_and_the_reason(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        no_confirm = post(client, remove_url(library_id, sid0), data={"reason": "重复了"})
        assert no_confirm.status_code == 422
        assert "invalid-input" in no_confirm.text
        assert sid0 in ids_of(library)

        no_reason = post(client, remove_url(library_id, sid0), data={"confirm": "yes"})
        assert no_reason.status_code == 422
        assert "invalid-input" in no_reason.text
        assert sid0 in ids_of(library)


def test_removing_from_the_page_deletes_and_reports(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        article_path = "wiki/references/annual-leave.md"
        response = post(
            client,
            remove_url(library_id, sid0),
            data={"confirm": "yes", "reason": "重复了"},
        )
        assert response.status_code == 200, response.text
        assert "已删除" in response.text
        assert "重复了" in response.text
        # the article cited only this source, so it is gone whole: its path as text, not a link
        assert article_path in response.text
        assert f'href="{view_path(library_id, article_path)}"' not in response.text
        assert "回到这份来源" not in response.text
        assert "回到库" in response.text
        assert sid0 not in ids_of(library)
        assert not (library.path / article_path).exists()
        subject = git("log", "-1", "--format=%s", cwd=library.path).strip()
        assert "重复了" in subject
        for area in ("raw", "wiki", "lore"):
            for file in (library.path / area).rglob("*"):
                if file.is_file():
                    assert "重复了" not in file.read_text(encoding="utf-8", errors="ignore")


def test_the_remove_confirm_form_posts_to_the_removal_route(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        sid1 = source_id_of(library, paths[1])
        article_path = "wiki/references/annual-leave.md"

        confirm = client.get(remove_url(library_id, sid0))
        assert confirm.status_code == 200, confirm.text
        method, action, fields = confirm_form(confirm.text)
        assert {"confirm", "reason"} <= fields.keys()
        response = client.request(
            method.upper(),
            action,
            data={"confirm": fields["confirm"], "reason": "重复了"},
            headers=SAME,
        )
        assert response.status_code == 200, response.text
        assert "已删除" in response.text
        assert client.get(f"/v1/libraries/{library_id}/sources/{sid0}").status_code == 404
        assert client.get(f"/v1/libraries/{library_id}/sources/{sid1}").status_code == 200
        assert sid0 not in ids_of(library) and sid1 in ids_of(library)
        assert not (library.path / article_path).exists()
        assert article_path in response.text
        subject = git("log", "-1", "--format=%s", cwd=library.path).strip()
        assert "重复了" in subject

        # Cancelling, leaving out the checkbox or leaving out the reason writes nothing.
        revision = library.revision()
        confirm = client.get(remove_url(library_id, sid1))
        assert confirm.status_code == 200, confirm.text
        method, action, fields = confirm_form(confirm.text)
        back = client.get(cancel_href(confirm.text))
        assert back.status_code == 200, back.text
        no_confirm = client.request(method.upper(), action, data={"reason": "重复了"}, headers=SAME)
        assert no_confirm.status_code == 422 and "invalid-input" in no_confirm.text
        no_reason = client.request(method.upper(), action, data={"confirm": fields["confirm"]}, headers=SAME)
        assert no_reason.status_code == 422 and "invalid-input" in no_reason.text
        assert sid1 in ids_of(library) and (library.path / paths[1]).exists()
        assert library.revision() == revision


def test_a_pdf_source_loses_its_original_with_it(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        data = pdf(text((72, HELVETICA, ["年度报告", "第一页"])), text((72, HELVETICA, ["第二页"])))
        made = client.post(
            f"/v1/libraries/{library_id}/sources",
            params={"filename": "report.pdf"},
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert made.status_code == 201, made.text
        pdf_sid = made.json()["id"]
        assert (library.path / "lore/originals" / f"{pdf_sid}.pdf").exists()
        response = post(
            client,
            remove_url(library_id, pdf_sid),
            data={"confirm": "yes", "reason": "不要了"},
        )
        assert response.status_code == 200, response.text
        assert "已删除" in response.text
        assert not (library.path / "lore/originals" / f"{pdf_sid}.pdf").exists()


def test_a_blocked_removal_is_an_error_page_and_deletes_nothing(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        other = "wiki/references/mixed.md"
        broken = article_text(
            "正文[^k1]。\n\n[^k1]: 写坏了的脚注定义\n",
            sources=(paths[0], paths[1]),
        )
        write_article(library, broken, path=other)
        revision = library.revision()
        response = post(
            client,
            remove_url(library_id, sid0),
            data={"confirm": "yes", "reason": "重复了"},
        )
        assert response.status_code == 409, response.text
        assert "remove-blocked" in response.text
        assert other in response.text
        assert library.revision() == revision
        assert sid0 in ids_of(library)
        assert (library.path / other).exists()


def test_the_removal_reason_is_escaped_on_the_result_page(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        response = post(
            client,
            remove_url(library_id, sid0),
            data={"confirm": "yes", "reason": "<script>alert(1)</script>"},
        )
        assert response.status_code == 200, response.text
        assert "<script" not in response.text


def test_the_remove_post_accepts_only_the_same_origin(tmp_path, monkeypatch):
    with versions_env(tmp_path, monkeypatch) as (client, library_id, paths, library):
        sid0 = source_id_of(library, paths[0])
        cross = client.post(
            remove_url(library_id, sid0),
            data={"confirm": "yes", "reason": "重复了"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert cross.status_code == 403
        assert sid0 in ids_of(library)
