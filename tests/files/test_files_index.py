"""The index of a library under ``files`` (LL-L6a-1 #143): the state of the two collections, the
update that brings them current, and the hook of the compile.

No real QMD runs here: one callable answers per command, saying what a QMD process would. The
library is real, Git included. The few checks that need the real QMD are run on this Mac once, and
their result is written into the pull request.
"""

import json

import jsonschema
import pytest

from files.files_tools import service
from lore_library.files_index import fingerprint, read_state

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
    assert "the update failed" in answer.json()["detail"]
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


def test_the_hook_updates_a_registered_collection_and_leaves_an_unregistered_one(tmp_path, monkeypatch):
    from lore_library.files_index import collection_names

    fake = FakeQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        hooks = client.app.state.hooks
        assert hooks.refresh_search_index(library) == "not-run"
        assert fake.only("update") == []  # never registered: the first search does it
        assert read_state(client.app.state.qmd_home) == {}
        (name, _) = collection_names(library.config().get("wiki_id"))
        fake.registered[name] = str(library.path / "wiki")
        hooks.relations_bytes(library, {})  # the wrapped hook answers this one, and does not fail
        assert hooks.refresh_search_index(library) == "updated"
        assert len(fake.only("update")) == 1
        recorded = read_state(client.app.state.qmd_home)
        assert recorded[name]["count"] == 5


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
        (name, _) = collection_names(library.config().get("wiki_id"))
        fake.registered[name] = "/somewhere/the/library/was/wiki"

        hooks.refresh_search_index(library)

        assert fake.registered[name] == str((library.path / "wiki").resolve())
        assert len(fake.only("update")) == 1
        recorded = read_state(client.app.state.qmd_home)
        assert recorded[name]["path"] == str((library.path / "wiki").resolve())
