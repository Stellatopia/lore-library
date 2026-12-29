"""#695: one raw occurrence, independent confirmation and exact disclosure."""

import json
from dataclasses import asdict
from datetime import date

import pytest
from network.test_scoped_alias_1 import seed, selection

from files.files_tools import service
from files.test_files_search import SearchQmd, replay, search
from lore_library import files_decisions as decisions
from lore_library.files_index import collection_names
from lore_library.files_mentions import library_mentions
from lore_library.library_disk import raw_file

NAME = "星河院"
ALIAS = "星河所"


def upload(library, filename, body):
    path, data = raw_file(filename, body.encode(), ingested=date(2026, 1, 1))
    library.apply({path: data}, "upload", "synthetic")
    return path


@pytest.fixture
def case(tmp_path, monkeypatch, request):
    fake = SearchQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        libs = []
        for name in ("a", "b"):
            key = client.post("/v1/libraries", json={"name": name}).json()["id"]
            libs.append(client.app.state.libraries.get(key))
        a, b = libs
        if getattr(request, "param", False):
            seed(a, "本地")
        upload(a, "a.md", "星河院发布简报。\n")
        upload(b, "private.md", "星河所内部记录。\n")
        hits, errors = library_mentions(a, NAME)
        (hit,) = [h for h in hits if h.article is None]
        assert not errors
        if not getattr(request, "param", False):
            assert hits == [hit] and not decisions.library_decisions(a)
        (other,), errors = library_mentions(b, ALIAS)
        assert not errors and not any(h.article is None for h in library_mentions(a, ALIAS)[0])
        _, raw = collection_names(a.wiki_id)
        fake.results[raw, NAME] = [replay(raw, hit.source.path[4:], 1, 1, 1)]
        yield a, b, hit, other, lambda query: search(client, a.wiki_id, query)["hits"]


def request_for(a, hit, *, disclosed=(ALIAS,)):
    revision = a.revision()
    token = decisions.single_alias_token(hit, revision)
    scope = (a.wiki_id, token, ALIAS)
    options = dict(
        single=hit,
        confirmed=lambda *args: args == scope,
        authorize=lambda *args: args[:2] == scope[:2] and args[2] in disclosed,
        approved={hit.source},
    )
    return (revision, token, ALIAS), options


def snapshot(*libs):
    return [(lib.git.head(), lib.git.run("status", "--porcelain")) for lib in libs]


def test_save_search_revoke(case):
    a, b, hit, other, find = case
    args, options = request_for(a, hit)
    before, remote = snapshot(a, b)
    assert not find(ALIAS)
    assert decisions.save_library_alias(a, *args, **options) == "saved"
    assert decisions.save_library_alias(a, *args, **options) == "exists"
    assert a.revision() == args[0] + 1
    assert a.git.run("diff", "--name-only", before[0], "HEAD").splitlines() == [
        "_index.md",
        "log.md",
        decisions.PATH,
    ]
    data = a.read_bytes(decisions.PATH)
    assert json.loads(data) == dict(
        decisions=[], truncated=False, single_aliases=[dict(mention=asdict(hit), saved_aliases=[ALIAS])]
    )
    for private in (other.source.path, other.source.source_id, b.wiki_id, other.context):
        assert private.encode() not in data
    assert not decisions.library_decisions(a)
    assert decisions.review_page_data(a)[1] == []
    assert not decisions.alias_matches(a, ALIAS, approved=set())
    (result,) = find(ALIAS)
    (ref,) = result["source_refs"]
    assert (ref["path"], ref["text"], ref["start_line"]) == (hit.source.path, hit.context, 1)
    assert "本库别名" in ref["alias_match"]
    saved = snapshot(a)
    with pytest.raises(decisions.LibraryError):
        decisions.edit_library_alias(a, *args, None)
    assert snapshot(a) == saved
    revision = a.revision()
    with pytest.raises(decisions.LibraryError):
        decisions.edit_library_alias(
            a, revision, decisions.single_alias_token(hit, revision), ALIAS, None, approved=set()
        )
    with pytest.raises(decisions.LibraryError):
        decisions.edit_library_alias(
            a, revision, decisions.single_alias_token(hit, revision), ALIAS, "未获准"
        )
    assert snapshot(a) == saved
    decisions.edit_library_alias(a, revision, decisions.single_alias_token(hit, revision), ALIAS, None)
    assert a.revision() == revision + 1
    changed = set(a.git.run("diff", "--name-only", saved[0][0], "HEAD").splitlines())
    assert changed - {"_index.md"} == {"log.md", decisions.PATH}
    assert json.loads(a.read_bytes(decisions.PATH)) == dict(decisions=[], truncated=False)
    assert not find(ALIAS)
    assert find(NAME)[0]["source_refs"][0]["path"] == hit.source.path
    assert snapshot(b) == [remote]
    assert not decisions.alias_matches(b, ALIAS)
    assert not decisions.library_decisions(b)


@pytest.mark.parametrize("change", ["text", "client", "unconfirmed", "approval", "version", "ambiguous"])
def test_reject_without_writes(case, change):
    a, b, hit, _, find = case
    args, options = request_for(a, hit)
    expected = "stale"
    if change == "text":
        args, options = request_for(a, hit, disclosed=())
        expected = "denied"
    elif change == "client":
        options["confirmed"] = True
        expected = "denied"
    elif change == "unconfirmed":
        options["confirmed"] = lambda *_: False
        expected = "denied"
    elif change == "approval":
        options["approved"] = set()
    elif change == "version":
        upload(a, "a.md", "星河院发布新版。\n")
        (new,), _ = library_mentions(a, NAME)
        assert new.source != hit.source
        options["approved"] = {new.source}
        args = (a.revision(), *args[1:])
    else:
        upload(a, "again.md", "星河院另有记录。\n")
        hits, _ = library_mentions(a, NAME)
        assert len(hits) == 2
        args, options = request_for(a, hit)
        options["approved"] = {h.source for h in hits}
    before = snapshot(a, b)
    assert decisions.save_library_alias(a, *args, **options) == expected
    assert not find(ALIAS)
    assert snapshot(a, b) == before
    assert not a.git.tracked(decisions.PATH)


@pytest.mark.parametrize("change", ["version", "ambiguous"])
def test_saved_binding_does_not_follow_new_evidence(case, change):
    a, b, hit, _, find = case
    args, options = request_for(a, hit)
    assert decisions.save_library_alias(a, *args, **options) == "saved"
    assert find(ALIAS)
    filename = "a.md" if change == "version" else "again.md"
    upload(a, filename, "星河院发布新版。\n")
    before = snapshot(a, b)
    assert not find(ALIAS)
    hits, _ = library_mentions(a, NAME)
    assert len(hits) == (1 if change == "version" else 2)
    args, options = request_for(a, hits[-1])
    options["approved"] = {h.source for h in hits}
    expected = "conflict" if change == "version" else "stale"
    assert decisions.save_library_alias(a, *args, **options) == expected
    assert snapshot(a, b) == before


def test_compile_preserves_single_without_creating_decision(case):
    a, b, hit, _, find = case
    args, options = request_for(a, hit)
    assert decisions.save_library_alias(a, *args, **options) == "saved"
    before = snapshot(a, b)
    changes = {}
    decisions.prepare_decisions(a, {}, changes, pytest.fail, {"notes": [], "scope": "all"})
    assert not changes
    assert not decisions.library_decisions(a)
    assert find(ALIAS)
    assert snapshot(a, b) == before


@pytest.mark.parametrize("case", [True], indirect=True)
def test_pair_and_single_share_conflict_checks(case):
    a, b, hit, _, find = case
    approved = {h.source for h in library_mentions(a, NAME)[0]}
    approved.update(h.source for h in library_mentions(a)[0])
    assert len(approved) == 2
    pair = dict(authorize=lambda *_: True, approved=approved)
    assert decisions.save_library_alias(a, *selection(a), ALIAS, **pair) == "saved"
    before = snapshot(a, b)
    args, options = request_for(a, hit)
    options["approved"] = approved
    assert decisions.save_library_alias(a, *args, **options) == "conflict"
    assert snapshot(a, b) == before
    decisions.edit_library_alias(a, *selection(a), ALIAS, None)
    args, options = request_for(a, hit)
    options["approved"] = approved
    assert decisions.save_library_alias(a, *args, **options) == "saved"
    before = snapshot(a, b)
    assert decisions.save_library_alias(a, *selection(a), ALIAS, **pair) == "conflict"
    assert snapshot(a, b) == before
    assert find(ALIAS)[0]["source_refs"][0]["path"] == hit.source.path
    assert len(decisions.library_decisions(a)) == 2
