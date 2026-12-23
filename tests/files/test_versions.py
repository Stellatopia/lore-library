"""The versions of a source (LL-L8a-1 #147), over a scripted model: expire, reinstate, PATCH and
the two history routes. Real Git in temporary directories, no database, no real model.
"""

import json
from datetime import date
from types import SimpleNamespace

from library_tools import git
from test_wiki_generate import SLUG, compiled, plan_reply, write_reply  # noqa: F401 - the fixture

import lore_library.files_versions as files_versions
from lore_library import frontmatter

SOURCES = "/v1/libraries/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
HISTORY = "/v1/libraries/{library_id}/history"
HISTORY_REVISION = HISTORY + "/{revision}"


def revision_text(response, label):
    """The text of a history revision response, naming what came back when it is not there."""
    body = response.json()
    keys = sorted(body) if isinstance(body, dict) else type(body).__name__
    assert response.status_code == 200, (label, response.status_code, keys)
    assert isinstance(body, dict) and "content" in body, (label, response.status_code, keys)
    return body["content"]


def compiled_library(client, library_id, model, paths):
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()
    assert report["status"] == "completed", report
    return report


def source_ids(client, library_id):
    listed = client.get(SOURCES.format(library_id=library_id)).json()["items"]
    return {item["path"]: item["id"] for item in listed}


def where(client, library_id):
    return client.app.state.libraries.get(library_id).path


def test_expire_reinstate_and_history(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    monkeypatch.setattr(files_versions, "today", lambda: date(2026, 7, 15))
    compiled_library(client, library_id, model, paths)
    library = client.app.state.libraries.get(library_id)
    ids = source_ids(client, library_id)
    path = paths[0]
    before_text = library.read_bytes(path).decode("utf-8")
    revision_before = library.revision()
    article_path = f"wiki/references/{SLUG}.md"
    article_before = library.read_bytes(article_path).decode("utf-8")
    updated = frontmatter.load(frontmatter.split(article_before)[0])["updated"]

    response = client.post(
        SOURCE.format(library_id=library_id, source_id=ids[path]) + "/expire",
        json={"valid_until": "2026-06-30", "reason": "换新规定"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revision"] == revision_before + 1
    assert body["source"]["status"] == "expired"
    assert body["source"]["valid_until"] == "2026-06-30"
    assert body["source"]["reason"] == "换新规定"
    assert body["source"]["superseded_by"] is None and body["source"]["supersedes"] == []
    assert body["affected_articles"] == [article_path]
    after_text = library.read_bytes(path).decode("utf-8")
    assert frontmatter.split(after_text)[1] == frontmatter.split(before_text)[1]  # the body is untouched
    after = frontmatter.load(frontmatter.split(after_text)[0])
    assert after["lore_status"] == "expired" and after["lore_valid_until"] == "2026-06-30"
    assert after["lore_reason"] == "换新规定"
    article = frontmatter.load(frontmatter.split(library.read_bytes(article_path).decode("utf-8"))[0])
    assert article["lore_needs_recompile"] == "true" and article["updated"] == updated
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").split("\n")
        if line
    ]
    assert any(
        row["kind"] == "article-cites-source" and row["path"] == path and row["source_status"] == "expired"
        for row in rows
    )
    subject = git("log", "-1", "--format=%s", cwd=where(client, library_id)).strip()
    assert subject == f"expire: {path} expired until 2026-06-30: 换新规定"

    page = client.get(HISTORY.format(library_id=library_id), params={"path": path}).json()
    assert page["exists"] is True and page["revisions"] == body["revision"]
    assert [c["operation"] for c in page["commits"]][:2] == ["expire", "ingest"]
    assert page["commits"][0]["summary"] == f"{path} expired until 2026-06-30: 换新规定"
    old_revision = page["commits"][1]["revision"]
    old_response = client.get(
        HISTORY_REVISION.format(library_id=library_id, revision=old_revision), params={"path": path}
    )
    old = revision_text(old_response, "old revision")
    old_fields = frontmatter.load(frontmatter.split(old)[0])
    assert old_fields["lore_status"] == "current" and "lore_reason" not in old_fields
    new_response = client.get(
        HISTORY_REVISION.format(library_id=library_id, revision=page["commits"][0]["commit"][:7]),
        params={"path": path},
    )
    new = revision_text(new_response, "new revision")
    assert frontmatter.load(frontmatter.split(new)[0])["lore_status"] == "expired"

    answer = client.post(SOURCE.format(library_id=library_id, source_id=ids[path]) + "/reinstate")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["source"]["status"] == "current"
    assert body["source"]["reason"] is None and body["source"]["valid_until"] is None
    assert frontmatter.split(library.read_bytes(path).decode("utf-8"))[1] == frontmatter.split(before_text)[1]
    assert git("log", "-1", "--format=%s", cwd=where(client, library_id)).strip() == (
        f"reinstate: {path} reinstated"
    )


def test_a_digit_only_short_commit_id_reads_its_commit_not_a_missing_revision():
    commit = "1234567890" * 4
    asked = []

    class Git:
        def run(self, *arguments):
            if arguments == ("rev-list", "HEAD"):
                return commit + "\n"
            if arguments == ("show", "-s", "--format=%cI", commit):
                return "2026-12-01T00:00:00+00:00\n"
            raise AssertionError(arguments)

        def command(self, arguments, check=True):
            asked.append(arguments)
            if arguments == ["rev-parse", "--verify", f"{commit[:7]}^{{commit}}"]:
                return SimpleNamespace(returncode=0, stdout=(commit + "\n").encode())
            if arguments == ["show", f"{commit}:raw/articles/a.md"]:
                return SimpleNamespace(returncode=0, stdout=b"lore_status: expired\n")
            raise AssertionError(arguments)

    library = SimpleNamespace(revision=lambda: 1, git=Git())

    answer = files_versions.history_content(library, "raw/articles/a.md", commit[:7])

    assert answer["content"] == "lore_status: expired\n"
    assert answer["commit"] == commit and answer["revision"] == 1
    assert asked[0] == ["rev-parse", "--verify", f"{commit[:7]}^{{commit}}"]


def test_expire_with_replaced_by_changes_both(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    monkeypatch.setattr(files_versions, "today", lambda: date(2026, 7, 15))
    compiled_library(client, library_id, model, paths)
    library = client.app.state.libraries.get(library_id)
    ids = source_ids(client, library_id)
    first, second = paths

    answer = client.post(
        SOURCE.format(library_id=library_id, source_id=ids[first]) + "/expire",
        json={"replaced_by": ids[second], "valid_until": "2026-06-30"},
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["source"]["status"] == "superseded" and body["source"]["superseded_by"] == ids[second]
    replaced = library.record(ids[second])
    assert replaced["frontmatter"]["lore_supersedes"] == [ids[first]]
    assert git("log", "-1", "--format=%s", cwd=where(client, library_id)).strip() == (
        f"expire: {first} superseded by {second} until 2026-06-30"
    )


def test_patch_changes_validity_and_a_repeat_commits_nothing(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    monkeypatch.setattr(files_versions, "today", lambda: date(2026, 7, 15))
    compiled_library(client, library_id, model, paths)
    library = client.app.state.libraries.get(library_id)
    ids = source_ids(client, library_id)
    second = paths[1]
    revision = library.revision()

    patch = client.patch(
        SOURCE.format(library_id=library_id, source_id=ids[second]),
        json={"valid_from": "2026-07-01", "valid_until": "2026-12-31", "reason": "新有效期"},
    )
    assert patch.status_code == 200, patch.text
    body = patch.json()
    assert body["revision"] == revision + 1
    assert body["source"]["status"] == "current" and body["source"]["valid_from"] == "2026-07-01"
    assert body["affected_articles"] == [f"wiki/references/{SLUG}.md"]
    assert git("log", "-1", "--format=%s", cwd=where(client, library_id)).strip() == (
        f'validity: {second} validity: valid_from 2026-07-01, valid_until 2026-12-31, reason "新有效期"'
    )

    again = client.patch(
        SOURCE.format(library_id=library_id, source_id=ids[second]),
        json={"valid_from": "2026-07-01", "valid_until": "2026-12-31", "reason": "新有效期"},
    )
    assert again.status_code == 200, again.text
    assert again.json()["revision"] == body["revision"]
    assert again.json()["affected_articles"] == []

    cleared = client.patch(
        SOURCE.format(library_id=library_id, source_id=ids[second]),
        json={"valid_from": None, "reason": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["source"]["valid_from"] is None and cleared.json()["source"]["reason"] is None
    assert cleared.json()["source"]["valid_until"] == "2026-12-31"


# -- LL-187 #187: a hand-broken article does not stop a version operation ------------------------


def test_expire_succeeds_when_an_article_cannot_be_parsed(compiled, monkeypatch):
    from datetime import date as date_type

    monkeypatch.setattr(files_versions, "today", lambda: date_type(2026, 7, 15))
    client, library_id, model, paths = compiled
    compiled_library(client, library_id, model, paths)
    library = client.app.state.libraries.get(library_id)
    ids = source_ids(client, library_id)
    article_path = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(article_path).decode("utf-8")
    library.apply({article_path: (text + "\n手改的脚注[^1]\n").encode("utf-8")}, "ingest", "a hand edit")

    response = client.post(
        SOURCE.format(library_id=library_id, source_id=ids[paths[0]]) + "/expire",
        json={"valid_until": "2026-06-30", "reason": "换新规定"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"]["status"] == "expired"
    assert any(article_path in warning for warning in body["warnings"]), body["warnings"]
    after = frontmatter.load(frontmatter.split(library.read_bytes(article_path).decode("utf-8"))[0])
    assert after["lore_needs_recompile"] == "true"
    assert git("log", "-1", "--format=%s", cwd=where(client, library_id)).strip() == (
        f"expire: {paths[0]} expired until 2026-06-30: 换新规定"
    )
