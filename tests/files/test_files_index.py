"""The index of a library under ``files`` (LL-L6a-1 #143): the state of the two collections, the
update that brings them current, and the hook of the compile.

No real QMD runs here: one callable answers per command, saying what a QMD process would. The
library is real, Git included. The few checks that need the real QMD are run on this Mac once, and
their result is written into the pull request.
"""

import json
import os

import jsonschema
import pytest
from test_pages_actions import make_client

from files.files_tools import service
from lore_library.files_index import fingerprint, read_state
from lore_library.problems import Problem

INDEX = "/v1/libraries/{library_id}/index"
FIELDS = {
    "engine",
    "mode",
    "collections",
    "wiki_files",
    "raw_files",
    "dirty",
    "current",
    "qmd_available",
    "built",
    "last_updated_at",
    "health",
}


class FakeQmd:
    """QMD of the test: the collections it holds registered, in memory, and what it answered.

    ``fail_update`` makes the next ``update`` exit 1. ``moved`` registers a collection under a path
    that is not the one the library is at now, as an archive or a restore leaves one.
    """

    def __init__(self):
        self.registered = {}
        self.calls = []
        self.fail_update = False
        self.available = True

    def __call__(self, *args):
        self.calls.append(args)
        if not self.available:
            return 1, "qmd is not running"
        if args[:2] == ("collection", "show"):
            if args[2] in self.registered:
                return 0, f"collection {args[2]}\n  Path: {self.registered[args[2]]}\n"
            return 1, "no such collection"
        if args[:2] == ("collection", "add"):
            self.registered[args[4]] = args[2]
            return 0, ""
        if args[:2] == ("collection", "remove"):
            self.registered.pop(args[2], None)
            return 0, ""
        if args[0] == "update":
            if self.fail_update:
                return 1, "the update failed"
            return 0, ""
        return 0, ""

    def only(self, verb):
        return [call for call in self.calls if call[0] == verb]


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    """A service with one library of one source, and the QMD of the test: the client, the library's
    id and the fake."""
    fake = FakeQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        assert made.status_code == 201, made.text
        library_id = made.json()["id"]
        uploaded = client.post(
            f"/v1/libraries/{library_id}/sources",
            params={"filename": "attendance.md"},
            content="全职员工每个工作日工作八小时。\n".encode(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert uploaded.status_code == 201, uploaded.text
        yield client, library_id, fake


def by_the_contract(client, body, schema):
    served = client.get("/openapi.json").json()
    jsonschema.validate(body, {"$ref": f"#/components/schemas/{schema}", "components": served["components"]})


def said(client, library_id):
    response = client.get(INDEX.format(library_id=library_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == FIELDS, body
    by_the_contract(client, body, "IndexStatus")
    return body


def refreshed(client, library_id):
    response = client.post(INDEX.format(library_id=library_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == FIELDS | {"duration_s"}, body
    assert isinstance(body["duration_s"], (int, float))
    by_the_contract(client, body, "IndexRefresh")
    return body


# -- the state of the index ----------------------------------------------------------------------


def test_get_says_what_is_there_before_anything_is_registered(indexed):
    client, library_id, fake = indexed
    body = said(client, library_id)
    assert body["engine"] == "qmd" and body["mode"] == "bm25"
    assert body["collections"]["wiki"].startswith("lib-")
    assert body["collections"]["raw"].startswith("raw-")
    assert body["wiki_files"] == 5  # the index of the wiki and one per category, theses included
    library = client.app.state.libraries.get(library_id)
    counted = len(
        [
            p
            for p in (library.path / "raw").rglob("*.md")
            if not any(part.startswith(".") for part in p.relative_to(library.path / "raw").parts[:-1])
        ]
    )
    assert body["raw_files"] == counted  # the index of raw/ and one per kind of source
    assert body["dirty"] is False
    assert body["current"] is False  # registered nowhere yet, so by no means current
    assert body["qmd_available"] is True
    assert body["built"] is False
    assert body["last_updated_at"] is None
    assert body["health"] == "missing"
    assert fake.only("update") == []


def test_post_brings_it_current_and_get_says_so(indexed):
    client, library_id, fake = indexed
    body = refreshed(client, library_id)
    assert body["current"] is True
    assert body["qmd_available"] is True
    assert body["built"] is True
    assert body["health"] == "available"
    assert body["last_updated_at"]
    assert fake.only("update")
    assert said(client, library_id)["current"] is True
    recorded = read_state(client.app.state.qmd_home)
    assert set(recorded) == {body["collections"]["wiki"], body["collections"]["raw"]}
    assert set(recorded[body["collections"]["wiki"]]) == {
        "path",
        "tree",
        "count",
        "max_mtime",
        "dirty",
        "updated_at",
    }
    assert recorded[body["collections"]["wiki"]]["count"] == 5
    assert recorded[body["collections"]["wiki"]]["updated_at"] == body["last_updated_at"]


def test_a_change_of_the_wiki_makes_it_stale_and_the_post_makes_it_current_again(indexed):
    client, library_id, fake = indexed
    refreshed(client, library_id)
    updates = len(fake.only("update"))
    library = client.app.state.libraries.get(library_id)
    article = library.path / "wiki" / "references" / "annual-leave.md"
    article.parent.mkdir(parents=True, exist_ok=True)
    article.write_text("# 年假\n\n全职员工每年享有十天年假。\n", encoding="utf-8")
    body = said(client, library_id)
    assert body["dirty"] is True
    assert body["wiki_files"] == 6  # one more article
    assert body["current"] is False
    assert len(fake.only("update")) == updates  # the GET of the state updated nothing
    assert refreshed(client, library_id)["current"] is True


def test_a_library_without_raw_says_no_raw_and_is_judged_on_the_wiki_alone(indexed, tmp_path):
    client, library_id, fake = indexed
    library = client.app.state.libraries.get(library_id)
    for path in sorted((library.path / "raw").rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    (library.path / "raw").rmdir()
    body = said(client, library_id)
    assert body["collections"]["raw"] is None
    assert body["raw_files"] is None
    refreshed(client, library_id)
    assert said(client, library_id)["current"] is True
    assert fake.only("update")  # the wiki alone was updated


# -- the refusals ---------------------------------------------------------------------------------


def test_a_library_that_is_not_there_is_404(indexed):
    client, _, fake = indexed
    nowhere = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
    assert client.get(INDEX.format(library_id=nowhere)).status_code == 404
    assert client.post(INDEX.format(library_id=nowhere)).status_code == 404


def test_an_archived_library_is_409(indexed):
    client, library_id, fake = indexed
    revision = client.get(f"/v1/libraries/{library_id}").headers["etag"].strip('"')
    done = client.post(f"/v1/libraries/{library_id}/archive", headers={"If-Match": f'"{revision}"'})
    assert done.status_code == 200, done.text
    assert client.get(INDEX.format(library_id=library_id)).status_code == 409
    assert client.post(INDEX.format(library_id=library_id)).status_code == 409


def test_without_the_binary_of_qmd_the_state_says_unavailable_and_a_refresh_is_503(tmp_path, monkeypatch):
    monkeypatch.delenv("LORE_LIBRARY_QMD_BIN", raising=False)
    with service(monkeypatch, tmp_path) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        library_id = made.json()["id"]
        answer = client.get(INDEX.format(library_id=library_id))
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["qmd_available"] is False
        assert body["built"] is False
        assert body["last_updated_at"] is None
        assert body["health"] == "unavailable"
        assert body["current"] is False
        refresh = client.post(INDEX.format(library_id=library_id))
        assert refresh.status_code == 503, refresh.text
        assert refresh.json()["type"].endswith("runtime-unavailable")


def test_a_stopped_qmd_reports_unavailable_and_keeps_what_was_built(indexed):
    client, library_id, fake = indexed
    built = refreshed(client, library_id)
    fake.available = False
    body = said(client, library_id)
    assert body["qmd_available"] is False
    assert body["health"] == "unavailable"
    assert body["built"] is True
    assert body["last_updated_at"] == built["last_updated_at"]
    assert body["current"] is False
    answer = client.post(INDEX.format(library_id=library_id))
    assert answer.status_code == 503, answer.text


def test_an_update_that_fails_is_503_and_leaves_nothing_recorded(indexed):
    client, library_id, fake = indexed
    fake.fail_update = True
    answer = client.post(INDEX.format(library_id=library_id))
    assert answer.status_code == 503, answer.text
    assert answer.json()["type"].endswith("runtime-unavailable")
    assert "qmd update failed" in answer.json()["detail"]
    assert "the update failed" not in answer.text
    assert read_state(client.app.state.qmd_home) == {}
    fake.fail_update = False
    assert refreshed(client, library_id)["current"] is True


def test_a_registered_path_that_moved_is_removed_and_added_again(indexed):
    client, library_id, fake = indexed
    library = client.app.state.libraries.get(library_id)
    wiki_id = library.config().get("wiki_id")
    fake.registered[f"lib-{wiki_id}"] = "/somewhere/the/library/was/topics/attendance/wiki"
    refreshed(client, library_id)
    adds = [call for call in fake.only("collection") if call[1] == "add"]
    assert str((library.path / "wiki").resolve()) in [call[2] for call in adds]


# -- the four numbers and the hook of the compile --------------------------------------------------


def test_the_four_numbers_of_a_layer(tmp_path):
    from lore_library.library_git import LibraryGit

    repo = tmp_path / "one"
    repo.mkdir()
    git = LibraryGit(repo)
    git.init()
    wiki = repo / "wiki"
    hidden = wiki / ".obsidian"
    hidden.mkdir(parents=True)
    (hidden / "note.md").write_text("not indexed\n", encoding="utf-8")
    assert fingerprint(git, "wiki") == {
        "tree": None,  # nothing committed below the directory yet
        "count": 0,
        "max_mtime": 0,
        "dirty": True,  # the note of the hidden directory is uncommitted, and it is below wiki/
    }
    article = wiki / "annual-leave.md"
    article.write_text("# 年假\n", encoding="utf-8")
    marks = fingerprint(git, "wiki")
    assert marks == {**marks, "count": 1, "dirty": True}
    assert marks["count"] == 1 and marks["dirty"] is True and marks["max_mtime"] > 0
    git.commit_all("one", None)
    committed = fingerprint(git, "wiki")
    assert committed["tree"] == git.run("rev-parse", "HEAD:wiki").strip()
    assert committed["dirty"] is False
    assert committed["count"] == 1


def test_the_hook_registers_both_collections_and_records_their_marks(tmp_path, monkeypatch):
    from lore_library.files_index import collection_names

    fake = FakeQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        hooks = client.app.state.hooks
        wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
        assert said(client, library_id)["current"] is False  # nothing registered yet
        assert fake.only("update") == []
        hooks.relations_bytes(library, {})  # the wrapped hook answers this one, and does not fail
        assert hooks.refresh_search_index(library) == "updated"
        assert len(fake.only("update")) == 1
        assert fake.registered == {
            wiki_name: str((library.path / "wiki").resolve()),
            raw_name: str((library.path / "raw").resolve()),
        }
        recorded = read_state(client.app.state.qmd_home)
        assert set(recorded) == {wiki_name, raw_name}
        assert recorded[wiki_name]["count"] == 5
        assert recorded[raw_name]["count"] == 6  # the index of raw/ and one per type
        for name, layer in ((wiki_name, "wiki"), (raw_name, "raw")):
            assert recorded[name]["path"] == str((library.path / layer).resolve())
            assert set(recorded[name]) == {"path", "tree", "count", "max_mtime", "dirty", "updated_at"}
        body = said(client, library_id)
        assert body["current"] is True
        assert body["built"] is True
        assert body["health"] == "available"
        assert body["last_updated_at"]


def test_the_hook_judges_a_library_without_raw_on_the_wiki_alone(indexed):
    client, library_id, fake = indexed
    library = client.app.state.libraries.get(library_id)
    hooks = client.app.state.hooks
    for path in sorted((library.path / "raw").rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    (library.path / "raw").rmdir()
    assert hooks.refresh_search_index(library) == "updated"
    assert len(fake.only("update")) == 1
    wiki_name = said(client, library_id)["collections"]["wiki"]
    assert set(fake.registered) == {wiki_name}
    assert set(read_state(client.app.state.qmd_home)) == {wiki_name}
    body = said(client, library_id)
    assert body["collections"]["raw"] is None
    assert body["raw_files"] is None
    assert body["current"] is True


def test_the_hook_does_not_claim_an_index_when_qmd_is_not_available(indexed):
    client, library_id, fake = indexed
    library = client.app.state.libraries.get(library_id)
    fake.available = False
    with pytest.raises(Problem) as failed:
        client.app.state.hooks.refresh_search_index(library)
    assert failed.value.kind == "runtime-unavailable"
    assert fake.only("update") == []
    assert read_state(client.app.state.qmd_home) == {}
    assert said(client, library_id)["current"] is False


def test_a_failed_hook_update_leaves_no_marks_that_could_look_current(indexed):
    client, library_id, fake = indexed
    library = client.app.state.libraries.get(library_id)
    hooks = client.app.state.hooks
    assert hooks.refresh_search_index(library) == "updated"
    assert read_state(client.app.state.qmd_home)
    fake.fail_update = True
    with pytest.raises(Problem) as failed:
        hooks.refresh_search_index(library)
    assert failed.value.kind == "runtime-unavailable"
    assert read_state(client.app.state.qmd_home) == {}
    assert said(client, library_id)["current"] is False
    fake.fail_update = False
    assert hooks.refresh_search_index(library) == "updated"
    assert said(client, library_id)["current"] is True


# -- the library moved (LL-188-4) -----------------------------------------------------------------


def test_ensure_current_updates_when_only_the_recorded_path_differs(indexed):
    client, library_id, fake = indexed
    body = refreshed(client, library_id)
    name = body["collections"]["wiki"]
    home = client.app.state.qmd_home
    library = client.app.state.libraries.get(library_id)
    state = read_state(home)
    state[name]["path"] = "/somewhere/the/library/was/wiki"
    (home / "state.json").write_text(json.dumps(state), encoding="utf-8")
    updates = len(fake.only("update"))

    refreshed(client, library_id)

    assert len(fake.only("update")) == updates + 1
    recorded = read_state(home)
    assert recorded[name]["path"] == str((library.path / "wiki").resolve())


def test_the_hook_re_registers_a_collection_whose_path_moved(tmp_path, monkeypatch):
    from lore_library.files_index import collection_names

    fake = FakeQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        hooks = client.app.state.hooks
        (wiki_name, raw_name) = collection_names(library.config().get("wiki_id"))
        fake.registered[wiki_name] = "/somewhere/the/library/was/wiki"
        fake.registered[raw_name] = "/somewhere/the/library/was/raw"

        assert hooks.refresh_search_index(library) == "updated"

        assert fake.registered[wiki_name] == str((library.path / "wiki").resolve())
        assert fake.registered[raw_name] == str((library.path / "raw").resolve())
        assert len(fake.only("update")) == 1
        recorded = read_state(client.app.state.qmd_home)
        assert recorded[wiki_name]["path"] == str((library.path / "wiki").resolve())
        assert recorded[raw_name]["path"] == str((library.path / "raw").resolve())
        assert said(client, library_id)["current"] is True


# -- a damaged or stale record never claims to be current (#250) -------------------------------


def a_library(client, name="attendance"):
    response = client.post("/v1/libraries", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_a_truncated_state_file_still_lets_pages_and_other_libraries_answer(tmp_path, monkeypatch):
    fake = FakeQmd()
    with make_client(tmp_path, monkeypatch, qmd=fake) as client:
        one, two = a_library(client, "attendance"), a_library(client, "overtime")
        assert refreshed(client, one)["current"] is True
        assert refreshed(client, two)["current"] is True
        home = client.app.state.qmd_home
        state = (home / "state.json").read_bytes()
        (home / "state.json").write_bytes(state[: len(state) // 2])

        for library_id in (one, two):
            body = said(client, library_id)
            assert body["current"] is False
            assert body["built"] is False
            assert body["last_updated_at"] is None
            assert body["health"] == "missing"
            page = client.get(f"/page/libraries/{library_id}")
            assert page.status_code == 200, page.text
            assert "索引：缺失" in page.text and "索引是最新的" not in page.text
        listed = client.get("/page/libraries")
        assert listed.status_code == 200, listed.text

        assert refreshed(client, one)["current"] is True
        assert said(client, two)["current"] is False  # the other library's record was lost
        assert refreshed(client, two)["current"] is True
        assert said(client, two)["current"] is True


def test_a_library_with_no_markdown_files_is_not_claimed_current(tmp_path, monkeypatch):
    fake = FakeQmd()
    with make_client(tmp_path, monkeypatch, qmd=fake) as client:
        library_id = a_library(client)
        library = client.app.state.libraries.get(library_id)
        for path in (library.path / "wiki").rglob("*.md"):
            path.unlink()
        body = refreshed(client, library_id)
        assert body["current"] is False
        assert body["built"] is False
        assert read_state(client.app.state.qmd_home).get(body["collections"]["wiki"]) is None


def test_an_unregistered_collection_is_not_current_until_rebuilt(indexed):
    client, library_id, fake = indexed
    body = refreshed(client, library_id)
    assert body["current"] is True
    fake.registered.pop(body["collections"]["wiki"])
    assert said(client, library_id)["current"] is False
    rebuilt = refreshed(client, library_id)
    assert rebuilt["current"] is True
    assert rebuilt["collections"]["wiki"] in fake.registered


def test_a_collection_registered_at_another_path_is_not_current(indexed):
    client, library_id, fake = indexed
    body = refreshed(client, library_id)
    fake.registered[body["collections"]["wiki"]] = "/somewhere/else/wiki"
    assert said(client, library_id)["current"] is False
    fixed = refreshed(client, library_id)
    assert fixed["current"] is True
    library = client.app.state.libraries.get(library_id)
    assert fake.registered[body["collections"]["wiki"]] == str((library.path / "wiki").resolve())


def test_a_recorded_path_that_differs_from_the_library_is_not_current(indexed):
    client, library_id, fake = indexed
    body = refreshed(client, library_id)
    home = client.app.state.qmd_home
    state = read_state(home)
    state[body["collections"]["wiki"]]["path"] = "/somewhere/the/library/used/to/be/wiki"
    (home / "state.json").write_text(json.dumps(state), encoding="utf-8")
    assert said(client, library_id)["current"] is False
    rebuilt = refreshed(client, library_id)
    assert rebuilt["current"] is True
    library = client.app.state.libraries.get(library_id)
    recorded = read_state(home)[body["collections"]["wiki"]]
    assert recorded["path"] == str((library.path / "wiki").resolve())


class ChangingQmd(FakeQmd):
    """QMD that changes the library while updating, once."""

    def __init__(self):
        super().__init__()
        self.on_update = None

    def __call__(self, *args):
        answer = super().__call__(*args)
        if args[0] == "update" and self.on_update is not None:
            change, self.on_update = self.on_update, None
            change()
        return answer


def test_content_that_changes_during_the_update_is_not_recorded(tmp_path, monkeypatch):
    fake = ChangingQmd()
    with make_client(tmp_path, monkeypatch, qmd=fake) as client:
        library_id = a_library(client)
        library = client.app.state.libraries.get(library_id)

        def add_an_article():
            article = library.path / "wiki" / "references" / "changed-during-update.md"
            article.parent.mkdir(parents=True, exist_ok=True)
            article.write_text("# 更新期间新增\n", encoding="utf-8")

        fake.on_update = add_an_article
        body = refreshed(client, library_id)
        assert body["current"] is False
        assert body["built"] is False
        home = client.app.state.qmd_home
        assert read_state(home).get(body["collections"]["wiki"]) is None
        rebuilt = refreshed(client, library_id)
        assert rebuilt["current"] is True
        assert rebuilt["built"] is True
        assert read_state(home)[body["collections"]["wiki"]]["count"] == 6


def test_a_same_length_dirty_file_is_not_claimed_current(tmp_path, monkeypatch):
    fake = FakeQmd()
    with make_client(tmp_path, monkeypatch, qmd=fake) as client:
        library_id = a_library(client)
        library = client.app.state.libraries.get(library_id)
        note = library.path / "wiki" / "references" / "draft.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text("# 草稿一\n\n第一版。\n", encoding="utf-8")
        assert refreshed(client, library_id)["current"] is True
        before = note.stat()
        note.write_text("# 草稿二\n\n第二版。\n", encoding="utf-8")
        os.utime(note, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert len(note.read_text(encoding="utf-8")) == len(
            "# 草稿一\n\n第一版。\n"
        )  # same length, same recorded mtime, still dirty
        assert said(client, library_id)["current"] is False
        rebuilt = refreshed(client, library_id)
        assert rebuilt["current"] is True


def test_fingerprint_retries_when_head_moves_during_the_scan(tmp_path):
    from lore_library.library_git import LibraryGit

    repo = tmp_path / "one"
    repo.mkdir()
    git = LibraryGit(repo)
    git.init()
    wiki = repo / "wiki"
    wiki.mkdir()
    (wiki / "one.md").write_text("# 一\n", encoding="utf-8")
    git.commit_all("one", None)
    raced = {"done": False}

    class Racing:
        directory = git.directory

        def command(self, arguments, check=True, **kwargs):
            result = git.command(arguments, check=check, **kwargs)
            if not raced["done"] and list(arguments)[:1] == ["rev-parse"]:
                raced["done"] = True
                (wiki / "two.md").write_text("# 二\n", encoding="utf-8")
                git.commit_all("two", None)
            return result

    marks = fingerprint(Racing(), "wiki")
    assert marks["tree"] == git.run("rev-parse", "HEAD:wiki").strip()
    assert marks["count"] == 2 and marks["dirty"] is False


def test_bad_qmd_process_output_is_unavailable(tmp_path, monkeypatch):
    binary = tmp_path / "invalid-output"
    binary.write_text("#!/bin/sh\nprintf '\\377'\n")
    binary.chmod(0o700)
    monkeypatch.setenv("LORE_LIBRARY_QMD_BIN", str(binary))
    with service(monkeypatch, tmp_path) as client:
        place = INDEX.format(library_id=a_library(client))
        status = client.get(place)
        assert status.status_code == 200 and status.json()["health"] == "unavailable"
        assert client.post(place).status_code == 503
