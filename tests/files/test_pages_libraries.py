"""The library-management pages (LL-204): change the title and the description of a library,
archive it from its page, restore it from the list of the archived libraries, and adopt a
directory of llm-wiki below ``topics/``.

No database, no browser, no model. The helpers are those of the other page tests and of the
interface tests: the interface helpers take a client, and the client of ``make_client`` is one.
"""

import asyncio
import json
import re

from test_library_hub_adopt import wiki
from test_library_routes import entry, listed, read
from test_pages_actions import make_client, post

from files.files_tools import library_root, runtime_dir

SAME = {"Sec-Fetch-Site": "same-origin"}


def make_library(client, name="attendance", **values):
    body = client.post("/v1/libraries", json={"name": name, **values})
    assert body.status_code == 201, body.text
    return body.json()


def form_of(page, ending):
    """The one form of the page whose ``action`` ends with ``ending``, as its inner HTML."""
    found = [
        form
        for form in re.findall(r'<form method="post" action="([^"]*)"[^>]*>(.*?)</form>', page, re.S)
        if form[0].endswith(ending)
    ]
    assert len(found) == 1, (ending, page)
    return found[0][1]


def hidden_revision(form):
    return re.search(r'name="revision" value="(\d+)"', form).group(1)


def archive_through_the_page(client, library_id, reason=""):
    confirm = client.get(f"/page/libraries/{library_id}/archive")
    assert confirm.status_code == 200, confirm.text
    revision = hidden_revision(confirm.text)
    data = {"revision": revision}
    if reason:
        data["reason"] = reason
    return post(client, f"/page/libraries/{library_id}/archive", data=data, follow_redirects=False)


# ---- the settings of a library ---------------------------------------------------------------


def test_the_library_page_has_a_settings_form_and_it_changes_the_title_and_the_description(
    tmp_path, monkeypatch
):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client, title="考勤和休假制度", description="全职员工的工作时间")
        page = client.get(f"/page/libraries/{body['id']}")
        assert page.status_code == 200, page.text
        form = form_of(page.text, "/settings")
        assert 'name="title" value="考勤和休假制度"' in form  # prefilled with what is there now
        assert 'name="description" value="全职员工的工作时间"' in form
        revision = hidden_revision(form)
        assert revision == str(read(client, body)["revision"])
        response = post(
            client,
            f"/page/libraries/{body['id']}/settings",
            data={"title": "考勤制度", "description": "每天八小时", "revision": revision},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        assert response.headers["location"] == f"/page/libraries/{body['id']}"
        page = client.get(f"/page/libraries/{body['id']}")
        assert "考勤制度" in page.text
        said = read(client, body)
        assert said["title"] == "考勤制度" and said["description"] == "每天八小时"


def test_a_settings_form_that_is_empty_or_old_is_refused_as_a_page(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client, title="考勤制度")
        url = f"/page/libraries/{body['id']}/settings"
        empty = post(client, url, data={"title": "", "description": "", "revision": "1"})
        assert empty.status_code == 422
        assert "状态码：422" in empty.text and "invalid-input" in empty.text

        client.patch(f"/v1/libraries/{body['id']}", json={"title": "别的"}, headers={"If-Match": '"1"'})
        stale = post(client, url, data={"title": "考勤制度", "description": "", "revision": "1"})
        assert stale.status_code == 412
        assert "stale-revision" in stale.text  # the page says the library has moved on

        moved = post(
            client,
            url,
            data={"title": "<b>x</b>", "description": "", "revision": "2"},
            follow_redirects=False,
        )
        assert moved.status_code == 303, moved.text
        page = client.get(f"/page/libraries/{body['id']}")
        assert "<b>x</b>" not in page.text
        assert "&lt;b&gt;x&lt;/b&gt;" in page.text


# ---- archiving from the page of the library --------------------------------------------------


def test_a_library_is_archived_from_its_page_and_listed_as_archived(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client, title="考勤和休假制度")
        page = client.get(f"/page/libraries/{body['id']}")
        assert "归档这个库" in page.text
        assert f'href="/page/libraries/{body["id"]}/archive"' in page.text

        confirm = client.get(f"/page/libraries/{body['id']}/archive")
        assert confirm.status_code == 200, confirm.text
        assert "不能编译" in confirm.text
        assert "文件一个不删" in confirm.text

        response = archive_through_the_page(client, body["id"], "被新库取代")
        assert response.status_code == 303, response.text
        assert response.headers["location"] == "/page/libraries"

        listing = client.get("/page/libraries")
        assert "已归档的库" in listing.text and "考勤和休假制度" in listing.text
        assert [item["name"] for item in listed(client, status="archived")["items"]] == ["attendance"]
        assert client.get(f"/page/libraries/{body['id']}").status_code == 409
        assert entry(client, body)["archive_reason"] == "被新库取代"


# ---- restoring from the list -----------------------------------------------------------------


def test_a_library_is_restored_from_the_list_of_the_archived_ones(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client, title="考勤和休假制度")
        archive_through_the_page(client, body["id"])
        listing = client.get("/page/libraries").text
        form = form_of(listing, "/restore")
        revision = hidden_revision(form)
        assert revision == str(listed(client, status="archived")["items"][0]["revision"])
        response = post(
            client,
            f"/page/libraries/{body['id']}/restore",
            data={"revision": revision},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        assert response.headers["location"] == f"/page/libraries/{body['id']}"
        assert client.get(f"/page/libraries/{body['id']}").status_code == 200
        assert [item["name"] for item in listed(client)["items"]] == ["attendance"]
        assert "已归档的库" not in client.get("/page/libraries").text


def test_a_restore_at_another_revision_is_refused_as_a_page(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client)
        archive_through_the_page(client, body["id"])
        revision = str(listed(client, status="archived")["items"][0]["revision"] + 1)
        response = post(
            client,
            f"/page/libraries/{body['id']}/restore",
            data={"revision": revision},
        )
        assert response.status_code == 412
        assert "stale-revision" in response.text


def test_a_row_without_a_revision_says_so_and_has_no_restore_form(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client)
        archive_through_the_page(client, body["id"])
        hub = client.app.state.hub
        monkeypatch.setattr(type(hub), "archived_revision", lambda self, name: None)
        page = client.get("/page/libraries")
        assert "读不到它的版本号" in page.text
        assert "/restore" not in page.text


# ---- adopting a directory of llm-wiki --------------------------------------------------------


def test_a_directory_of_llm_wiki_is_adopted_from_the_pages(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        assert "/page/libraries/adopt" in client.get("/page/libraries").text
        root = client.app.state.hub.path
        assert "没有还没接管的目录" in client.get("/page/libraries/adopt").text
        wiki(root, name="attendance")
        page = client.get("/page/libraries/adopt")
        assert page.status_code == 200, page.text
        assert "attendance" in page.text
        assert "/page/libraries/adopt/confirm?name=attendance" in page.text
        confirm = client.get("/page/libraries/adopt/confirm", params={"name": "attendance"})
        assert confirm.status_code == 200, confirm.text
        response = post(
            client,
            "/page/libraries/adopt",
            data={"name": "attendance", "confirm": "yes"},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        assert client.get(response.headers["location"]).status_code == 200
        items = listed(client)["items"]
        assert [item["name"] for item in items] == ["attendance"]
        assert entry(client, items[0])["id"] == items[0]["id"]
        assert "attendance" not in client.get("/page/libraries/adopt").text


def test_adopting_from_the_page_is_refused_as_the_interface_refuses_it(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        root = client.app.state.hub.path
        wiki(root, name="attendance")
        no_confirm = post(client, "/page/libraries/adopt", data={"name": "attendance"})
        assert no_confirm.status_code == 422
        assert "attendance" in client.get("/page/libraries/adopt").text  # nothing was adopted

        broken = root / "topics" / "broken"
        (broken / "wiki" / "references").mkdir(parents=True)
        (broken / "config.md").write_text(
            "---\ntitle: Broken\n---\n\n# Wiki Configuration\n", encoding="utf-8"
        )
        refused = post(client, "/page/libraries/adopt", data={"name": "broken", "confirm": "yes"})
        assert refused.status_code == 422
        assert "invalid-library" in refused.text and "llm-wiki lint --fix" in refused.text

        first = post(
            client,
            "/page/libraries/adopt",
            data={"name": "attendance", "confirm": "yes"},
            follow_redirects=False,
        )
        assert first.status_code == 303, first.text
        again = post(client, "/page/libraries/adopt", data={"name": "attendance", "confirm": "yes"})
        assert again.status_code == 409
        assert "duplicate-library-name" in again.text


# ---- the rules every page POST obeys ---------------------------------------------------------


def test_an_archive_from_another_site_is_refused(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client)
        cross = client.post(
            f"/page/libraries/{body['id']}/archive",
            data={"revision": "1"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert cross.status_code == 403
        assert "cross-origin-request" in cross.text


def test_the_library_list_and_library_page_read_files_off_the_event_loop(tmp_path, monkeypatch):
    """#224: the file and Git reads of both routes run in a worker thread, not the event loop."""
    from lore_library.page import routes

    with make_client(tmp_path, monkeypatch) as client:
        library_id = make_library(client)["id"]
        hub = client.app.state.hub
        readings = []

        def on_loop(name, real):
            def call(*args, **kwargs):
                try:
                    asyncio.get_running_loop()
                    on_event_loop = True
                except RuntimeError:
                    on_event_loop = False
                readings.append((name, on_event_loop))
                return real(*args, **kwargs)

            return call

        monkeypatch.setattr(hub, "libraries", on_loop("libraries", hub.libraries))
        monkeypatch.setattr(hub, "entry", on_loop("entry", hub.entry))
        original_snapshot = routes.Snapshot

        class RecordingSnapshot(original_snapshot):
            def __init__(self, library):
                try:
                    asyncio.get_running_loop()
                    on_event_loop = True
                except RuntimeError:
                    on_event_loop = False
                readings.append(("snapshot", on_event_loop))
                super().__init__(library)

        monkeypatch.setattr(routes, "Snapshot", RecordingSnapshot)
        assert client.get("/page/libraries").status_code == 200
        assert client.get(f"/page/libraries/{library_id}").status_code == 200

    assert {name for name, _ in readings} == {"libraries", "entry", "snapshot"}
    assert not any(on_event_loop for _, on_event_loop in readings)


def test_the_pages_escape_what_the_registry_holds(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client, title="考勤 <b>和</b> 休假", description="描述 & 更多")
        listing = client.get("/page/libraries")
        assert "<b>" not in listing.text
        assert "&lt;b&gt;" in listing.text and "&amp;" in listing.text
        page = client.get(f"/page/libraries/{body['id']}")
        assert "<b>" not in page.text and "&lt;b&gt;" in page.text
        assert json.dumps(entry(client, body)["description"]) is not None  # the registry is untouched


def test_the_pages_show_no_absolute_paths(tmp_path, monkeypatch):
    """The pages name libraries by title and name, never by where they are on disk (LL-204)."""
    with make_client(tmp_path, monkeypatch) as client:
        body = make_library(client, title="考勤和休假制度")
        paths = [str(tmp_path), str(library_root(tmp_path)), str(runtime_dir(tmp_path))]
        page = client.get(f"/page/libraries/{body['id']}")
        assert page.status_code == 200, page.text
        for shown in paths:
            assert shown not in page.text

        archive_through_the_page(client, body["id"], reason="被新库取代")
        listing = client.get("/page/libraries")
        assert "已归档的库" in listing.text  # the archived section is there
        for shown in [*paths, "topics/.archive"]:
            assert shown not in listing.text
