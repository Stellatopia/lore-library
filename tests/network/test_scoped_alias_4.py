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


@pytest.fixture
def completed(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from network.test_query_confirmation_4 import choose

    from lore_library import files_ask
    from lore_library.files_search import SearchOutcome
    from lore_library.library_disk import DiskLibrary
    from lore_library.network.alias_saves import AliasSaves
    from lore_library.runs import new_run

    libraries, approvals, hits, offers = {}, {}, {}, []
    names = (NAME, ALIAS, "第三方")
    for index, name in enumerate(names):
        lib = DiskLibrary.create(tmp_path / str(index), name=f"library-{index}")
        libraries[lib.wiki_id] = lib
        text = name + ("编号A7，项目：探月。" if index == 0 else "编号A7，金额十万元。")
        upload(lib, "article.md", text)
        (hit,) = library_mentions(lib, name)[0]
        approvals[lib.wiki_id] = {hit.source}
        excerpt = dict(
            asdict(hit.source),
            title="材料",
            type="notes",
            status="current",
            text=text,
            start_line=1,
            end_line=1,
            page=None,
            file_line_start=1,
        )
        hits[lib.wiki_id] = [dict(layer="raw", source_refs=[excerpt])]
    a, b, c = libraries.values()
    allowed = set(libraries)
    pending = AliasSaves(
        libraries,
        approved=approvals.get,
        authorize=lambda key, pair: key in allowed and pair == names[:2],
        offer=lambda ref, choices: offers.append((ref, choices)),
    )
    monkeypatch.setattr(
        files_ask, "search_library", lambda lib, *_: SearchOutcome(hits[lib.wiki_id], {}, True, [])
    )
    model = Mock()

    def ask(selection=None):
        run = new_run(tmp_path, "ask", a.wiki_id)
        return files_ask._ask(
            "项目和金额能否归给同一家机构？",
            [(a, a.wiki_id), (b, b.wiki_id)],
            model,
            8,
            60000,
            None,
            None,
            run,
            pending,
            selection,
        )

    before = snapshot(a, b, c)
    selection = choose(ask())
    assert not offers and pending.save(selection["pair_ref"], {a.wiki_id: ALIAS}) is None
    assert ask(selection)["grounding_status"] == "grounded"
    assert snapshot(a, b, c) == before
    model.complete.assert_not_called()
    ref, choices = offers.pop()
    assert choices == {a.wiki_id: ALIAS, b.wiki_id: NAME}
    yield pending, ref, choices, a, b, c, allowed, approvals
    for lib in libraries.values():
        lib.close()


def test_explicit_targets_only(completed):
    pending, ref, choices, a, b, c, _, _ = completed
    before = snapshot(a, b, c)
    assert pending.save(ref, {**choices, c.wiki_id: NAME}) is None
    assert pending.save(ref, {**choices, b.wiki_id: "改名"}) is None
    assert snapshot(a, b, c) == before
    assert pending.save(ref, choices) == dict.fromkeys(choices, "saved")
    assert snapshot(c) == before[2:]
    assert decisions.alias_matches(a, ALIAS) and decisions.alias_matches(b, NAME)
    assert not decisions.library_decisions(a) and not decisions.library_decisions(b)
    saved = snapshot(a, b, c)
    assert pending.save(ref, choices) == dict.fromkeys(choices, "saved")
    assert snapshot(a, b, c) == saved


@pytest.mark.parametrize("change", ["stale", "denied"])
def test_partial_retry(completed, change):
    pending, ref, choices, a, b, c, allowed, approvals = completed
    before = snapshot(b, c)
    original = approvals[b.wiki_id]
    if change == "stale":
        approvals[b.wiki_id] = set()
    else:
        allowed.remove(b.wiki_id)
    assert pending.save(ref, choices) == {a.wiki_id: "saved", b.wiki_id: change}
    assert snapshot(b, c) == before
    first = snapshot(a)
    approvals[b.wiki_id] = original
    allowed.add(b.wiki_id)
    assert pending.save(ref, {b.wiki_id: NAME}) == {b.wiki_id: "saved"}
    assert snapshot(a) == first and snapshot(c) == before[1:]


def test_expired_and_changed_scope(completed, monkeypatch):
    pending, ref, choices, a, b, c, _, _ = completed
    before = snapshot(a, b, c)
    assert pending.save("forged", choices) is None
    assert pending.save(ref, {}) is None
    assert pending.save(ref, {a.wiki_id: True}) is None
    monkeypatch.setattr(pending, "lifetime_seconds", 0)
    assert pending.save(ref, choices) is None
    assert snapshot(a, b, c) == before


def test_single_target_and_changed_revision(completed):
    pending, ref, choices, a, b, c, _, _ = completed
    before = snapshot(b, c)
    assert pending.save(ref, {a.wiki_id: ALIAS}) == {a.wiki_id: "saved"}
    assert snapshot(b, c) == before
    upload(b, "new.md", "新增文件。")
    after = snapshot(a, b, c)
    assert pending.save(ref, {b.wiki_id: NAME}) == {b.wiki_id: "stale"}
    assert snapshot(a, b, c) == after


@pytest.mark.parametrize("choice", ["different", "uncertain", "cancel"])
def test_no_offer_for_other_choices(choice, monkeypatch):
    from network.test_query_confirmation_3 import NET, QUESTION
    from network.test_query_confirmation_4 import choose

    from lore_library.network.alias_saves import AliasSaves

    offers = []
    pending = AliasSaves({}, approved=pytest.fail, authorize=pytest.fail, offer=offers.append)
    groups = [dict(status="pending", pair_ref="one")]
    assert pending.apply(None, (NET, QUESTION), groups)
    selected = choose(dict(grounding_status="pending_confirmation", confirmation=groups[0]), choice)
    result = pending.apply(selected, (NET, QUESTION), [dict(status="pending", pair_ref="two")])
    pending._completed(dict(grounding_status="grounded", confirmation=result[0]))
    assert not offers
    assert pending.save("one", {"a": ALIAS}) is None


@pytest.mark.parametrize("change", ["none", "approval", "denied", "admission"])
def test_network_requires_existing_review(completed, change):
    from unittest.mock import Mock

    from network.test_query_confirmation_3 import NET

    from lore_library.network.entity_decisions_store import pair_key, review_state

    pending, _, _, a, b, c, allowed, approvals = completed
    store = Mock()
    pending.networks[NET] = store
    allowed.add(NET)
    offers = []
    pending.offer = lambda ref, choices: offers.append((ref, choices))
    before = snapshot(a, b, c)
    left, right = (library_mentions(lib, name)[0][0] for lib, name in ((a, NAME), (b, ALIAS)))
    group = dict(status="same", origin="query-user", left=asdict(left), right=asdict(right))
    answer = dict(grounding_status="grounded", confirmation=group)
    store.get.return_value = None
    pending._completed(answer)
    assert NET not in offers.pop()[1]
    _, first, second = store.get.call_args.args
    row = dict(
        left=dict(mention=first, alias=NAME, meaning=None, admission="a"),
        right=dict(mention=second, alias=ALIAS, meaning=None, admission="b"),
        decision="same",
        source="user",
        searchable=False,
        alias_revision=0,
    )
    store.get.return_value = row
    pending._completed(answer)
    ref, choices = offers.pop()
    assert choices[NET] == (NAME, ALIAS)
    if change != "none":
        if change == "approval":
            approvals[b.wiki_id] = set()
        elif change == "denied":
            allowed.remove(NET)
        else:
            store.get.return_value = None
        expected = "denied" if change == "denied" else "stale"
        assert pending.save(ref, {NET: choices[NET]}) == {NET: expected}
        store.act.assert_not_called()
        assert not row["searchable"] and row["alias_revision"] == 0
        assert snapshot(a, b, c) == before
        return
    store.act.return_value = dict(row, searchable=True)
    assert pending.save(ref, {NET: choices[NET]}) == {NET: "saved"}
    store.act.assert_called_once_with(NET, pair_key(first, second), "save_alias", expected=review_state(row))
    store.register.assert_not_called()
    assert snapshot(a, b, c) == before
