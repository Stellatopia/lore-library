"""The history pages of the ``files`` storage (LL-206): the 历史 link on a source page and an
article page, the list of the commits of one file, and one revision of it as it was then.

No database, no model: the library lives on a temporary root, Git is real, and the changes are
made through the JSON interface of the versions routes.
"""

import difflib
from html import escape, unescape
from urllib.parse import urlencode

from test_files_search import LEAVE, upload
from test_pages import article_file, hrefs, query_of, write
from test_pages_actions import make_client, post

from lore_library.page import views

ARTICLE = "wiki/references/annual-leave.md"


def library_id_of(client, name="attendance"):
    return client.post("/v1/libraries", json={"name": name}).json()["id"]


def source_ids(client, library_id):
    listed = client.get(f"/v1/libraries/{library_id}/sources").json()["items"]
    return {item["path"]: item["id"] for item in listed}


def history_links(document):
    return [href for href in hrefs(document) if "/history?" in href]


def revision_links(document):
    return [href for href in hrefs(document) if "/history/view?" in href]


def diff_links(document):
    return [href for href in hrefs(document) if "/history/diff?" in href]


def expire(client, library_id, source_id, **values):
    response = post(
        client,
        f"/v1/libraries/{library_id}/sources/{source_id}/expire",
        json=values,
    )
    assert response.status_code == 200, response.text
    return response


def test_source_and_article_pages_have_a_history_link(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)

        page = client.get(views.view_url(library_id, path))
        assert page.status_code == 200, page.text
        links = history_links(page.text)
        assert len(links) == 1, page.text
        query = query_of(links[0])
        assert query["path"] == path

        library = client.app.state.libraries.get(library_id)
        write(
            library.path,
            ARTICLE,
            article_file("年假", "references", [path], ["全职员工每年享有十天年假。"], []),
        )
        library.sync()
        page = client.get(views.view_url(library_id, ARTICLE))
        assert page.status_code == 200, page.text
        links = history_links(page.text)
        assert len(links) == 1, page.text
        assert query_of(links[0])["path"] == ARTICLE

        # config.md and the like have no history link
        page = client.get(views.view_url(library_id, "config.md"))
        assert page.status_code == 200, page.text
        assert not history_links(page.text)


def test_history_page_lists_commits_newest_first(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        source_id = source_ids(client, library_id)[path]
        expire(client, library_id, source_id, reason="换新规定")

        page = client.get(f"/page/libraries/{library_id}/history?{urlencode({'path': path})}")
        assert page.status_code == 200, page.text
        assert "改过 2 次" in page.text
        root = str(client.app.state.libraries.get(library_id).path)
        assert root not in page.text
        assert page.text.index("expire") < page.text.index("ingest")
        assert "换新规定" in page.text
        rows = page.text.count('<tr class="history-row">')
        assert rows == 2, page.text
        links = revision_links(page.text)
        assert len(links) == 2
        revisions = {query_of(href)["revision"] for href in links}
        assert len(revisions) == 2
        assert all(query_of(href)["path"] == path for href in links)


def test_revision_page_shows_the_content_of_that_version(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        source_id = source_ids(client, library_id)[path]
        expire(client, library_id, source_id, reason="换新规定", valid_until="2026-06-30")
        page = client.get(f"/page/libraries/{library_id}/history?{urlencode({'path': path})}")
        links = revision_links(page.text)
        assert len(links) == 2, page.text
        ingest, expired = links[-1], links[0]  # newest first: the expire row, then the ingest row

        first = client.get(ingest)
        assert first.status_code == 200, first.text
        assert "不是现在的内容" in first.text
        assert "全职员工每年享有十天年假，按入职日期折算。" in first.text
        assert "lore_status: &quot;expired&quot;" not in first.text

        second = client.get(expired)
        assert second.status_code == 200, second.text
        assert "不是现在的内容" in second.text
        assert "lore_status: &quot;expired&quot;" in second.text
        root = str(client.app.state.libraries.get(library_id).path)
        assert root not in first.text
        assert root not in second.text


def test_each_revision_shows_the_difference_from_the_one_before(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        source_id = source_ids(client, library_id)[path]
        expire(client, library_id, source_id, reason="换新规定", valid_until="2026-06-30")
        reinstated = post(client, f"/v1/libraries/{library_id}/sources/{source_id}/reinstate", json={})
        assert reinstated.status_code == 200, reinstated.text
        changed = client.patch(
            f"/v1/libraries/{library_id}/sources/{source_id}",
            json={"valid_from": "2027-01-01", "valid_until": "2027-12-31", "reason": "顺延"},
        )
        assert changed.status_code == 200, changed.text

        history = client.get(f"/page/libraries/{library_id}/history?{urlencode({'path': path})}")
        assert history.status_code == 200, history.text
        assert history.text.count('<tr class="history-row">') == 4, history.text
        assert history.text.count(">查看改动</a>") == 4, history.text
        links = diff_links(history.text)
        assert len(links) == 4

        contents = {}
        for href in links:
            revision = int(query_of(href)["revision"])
            answer = client.get(f"/v1/libraries/{library_id}/history/{revision}?{urlencode({'path': path})}")
            assert answer.status_code == 200, answer.text
            contents[revision] = answer.json()["content"]
        revisions = sorted(contents)
        for older, newer in zip(revisions, revisions[1:], strict=False):
            href = next(href for href in links if int(query_of(href)["revision"]) == newer)
            page = client.get(href)
            assert page.status_code == 200, page.text
            expected = "\n".join(
                difflib.unified_diff(
                    contents[older].splitlines(),
                    contents[newer].splitlines(),
                    fromfile=f"第 {older} 版",
                    tofile=f"第 {newer} 版",
                    lineterm="",
                )
            )
            assert escape(expected) in page.text, page.text
        oldest = next(href for href in links if int(query_of(href)["revision"]) == revisions[0])
        first = client.get(oldest)
        assert first.status_code == 200, first.text
        assert "这是最早的一版" in first.text
        assert escape(f"+{contents[revisions[0]].splitlines()[0]}") in unescape(first.text)


def test_history_diff_errors_are_the_existing_error_pages(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        base = f"/page/libraries/{library_id}/history/diff"

        missing = client.get(f"{base}?{urlencode({'path': path, 'revision': 999})}")
        assert missing.status_code == 404, missing.text
        assert "revision-not-found" in missing.text

        mistyped = client.get(f"{base}?{urlencode({'path': path, 'revision': 'abc'})}")
        assert mistyped.status_code == 422, mistyped.text
        assert "invalid-input" in mistyped.text

        no_revision = client.get(f"{base}?{urlencode({'path': path})}")
        assert no_revision.status_code == 422, no_revision.text
        assert "invalid-input" in no_revision.text


def test_history_errors_are_the_existing_error_pages(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)

        missing = client.get(
            f"/page/libraries/{library_id}/history/view?{urlencode({'path': path, 'revision': 999})}"
        )
        assert missing.status_code == 404, missing.text
        assert "revision-not-found" in missing.text

        mistyped = client.get(
            f"/page/libraries/{library_id}/history/view?{urlencode({'path': path, 'revision': 'abc'})}"
        )
        assert mistyped.status_code == 422, mistyped.text
        assert "invalid-input" in mistyped.text

        # revision 1 is the initial commit of the library, before the file was uploaded
        absent = client.get(
            f"/page/libraries/{library_id}/history/view?{urlencode({'path': path, 'revision': 1})}"
        )
        assert absent.status_code == 404, absent.text
        assert "path-not-found" in absent.text

        no_path = client.get(f"/page/libraries/{library_id}/history")
        assert no_path.status_code == 422, no_path.text
        assert "invalid-input" in no_path.text

        no_revision = client.get(f"/page/libraries/{library_id}/history/view?{urlencode({'path': path})}")
        assert no_revision.status_code == 422, no_revision.text
        assert "invalid-input" in no_revision.text


def test_user_given_reason_is_escaped(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        source_id = source_ids(client, library_id)[path]
        expire(client, library_id, source_id, reason="<script>alert(1)</script>")

        page = client.get(f"/page/libraries/{library_id}/history?{urlencode({'path': path})}")
        assert page.status_code == 200, page.text
        assert "<script" not in page.text
        assert "&lt;script&gt;" in page.text
        links = {query_of(href)["revision"]: href for href in revision_links(page.text)}
        revision = client.get(max(links.values(), key=lambda href: int(query_of(href)["revision"])))
        assert revision.status_code == 200, revision.text
        assert "<script" not in revision.text
        assert "&lt;script&gt;" in revision.text


def test_removed_source_keeps_its_history(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        source_id = source_ids(client, library_id)[path]
        removed = post(
            client,
            f"/v1/libraries/{library_id}/sources/{source_id}/remove",
            json={"reason": "错了"},
        )
        assert removed.status_code == 200, removed.text

        page = client.get(f"/page/libraries/{library_id}/history?{urlencode({'path': path})}")
        assert page.status_code == 200, page.text
        assert "这个文件现在不在库里了" in page.text
        assert page.text.count('<tr class="history-row">') == 2, page.text
        assert "回到这份文件" not in page.text
        assert "回到库" in page.text


def test_article_history_lists_the_hand_commits(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = library_id_of(client)
        path = upload(client, library_id, "leave.md", LEAVE)
        library = client.app.state.libraries.get(library_id)
        write(
            library.path,
            ARTICLE,
            article_file("年假", "references", [path], ["全职员工每年享有十天年假。"], []),
        )
        library.sync()
        write(
            library.path,
            ARTICLE,
            article_file("年假", "references", [path], ["全职员工每年享有十天年假，按入职日期折算。"], []),
        )
        library.sync()

        page = client.get(f"/page/libraries/{library_id}/history?{urlencode({'path': ARTICLE})}")
        assert page.status_code == 200, page.text
        assert page.text.count('<tr class="history-row">') == 2, page.text
        assert page.text.count('<td class="history-operation">sync</td>') == 2, page.text
