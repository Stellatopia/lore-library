"""#649: real personal files and HTTP, fixed QMD responses and answer."""

from datetime import date
from unittest.mock import Mock

import pytest
from network.test_scoped_alias_1 import ARTICLE, seed, selection

from files.files_tools import service
from files.test_files_search import SearchQmd, replay, search
from lore_library.files_decisions import (
    PATH,
    alias_matches,
    edit_library_alias,
    library_decisions,
    save_library_alias,
)
from lore_library.files_index import collection_names
from lore_library.knowledge.llm import ModelResponse
from lore_library.library_disk import raw_file

HEADERS = {"Host": "localhost", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def saved(tmp_path, monkeypatch):
    fake, model = SearchQmd(), Mock()
    model.complete.return_value = ModelResponse(
        '{"status":"answered","answer":"北京研究院。[E1]","missing":null}', None, {"outcome": "ok"}
    )
    with service(monkeypatch, tmp_path, qmd=fake, model=model) as client:
        key = client.post("/v1/libraries", json={"name": "selected"}).json()["id"]
        library = client.app.state.libraries.get(key)
        ref = seed(library, "北京", first="研究院")
        for index, alias in [(0, "北京研究所"), (1, "另一个")]:
            assert (
                save_library_alias(
                    library, *selection(library, index), alias, authorize=lambda *_: True, approved={ref}
                )
                == "saved"
            )
        yield client, key, library, ref, fake, model


def test_alias_to_exact_line_and_answer(saved):
    client, key, library, ref, fake, model = saved
    path, data = raw_file("other.md", "同名的北京研究院不相关。".encode(), ingested=date(2026, 1, 1))
    library.apply({path: data}, "upload", "other object")
    before = library.revision()
    _, raw = collection_names(key)
    fake.results[raw, "北京研究院"] = [replay(raw, ref.path[4:], 1, 1, 1)]
    (direct,) = search(client, key, "北京研究院")["hits"]
    assert direct["source_refs"][0]["path"] == ref.path
    question = "北京研究所在哪里？"
    (hit,) = search(client, key, question)["hits"]
    assert "本库别名" in hit["snippet"] and "北京研究院" in hit["snippet"]
    (source,) = hit["source_refs"]
    assert (source["path"], source["start_line"], source["end_line"]) == (ref.path, 2, 2)
    assert source["text"].startswith("北京研究院") and "研究所" not in source["text"]
    body = client.post(f"/v1/libraries/{key}/ask", json={"question": question}).json()
    assert body["grounding_status"] == "grounded"
    assert body["references"][0]["alias_match"] == source["alias_match"]
    prompt = model.complete.call_args.args[0].prompt
    assert "本库别名" in prompt and "北京研究院" in prompt and "不相关" not in prompt
    fake.results[raw, question] = [replay(raw, path[4:], 1, 1, 1)]
    mixed = search(client, key, question)["hits"]
    assert [item["score"]["semantics"] for item in mixed] == ["alias", "bm25"]
    assert [item["source_refs"][0]["path"] for item in mixed] == [ref.path, path]
    assert len(search(client, key, question, top_k=1)["hits"]) == 1
    assert library.revision() == before


def test_wiki_and_alias_share_verified_evidence(saved):
    client, key, library, ref, fake, model = saved
    query = "北京研究所"
    assert not alias_matches(library, query, approved=set())
    assert alias_matches(library, query, approved={ref})
    wiki, _ = collection_names(key)
    fake.results[wiki, query] = [replay(wiki, ARTICLE.removeprefix("wiki/"), 1, 1, 1)]
    result = search(client, key, query)
    assert not result["fallback"]
    assert [hit["layer"] for hit in result["hits"]] == ["wiki", "raw"]
    body = client.post(f"/v1/libraries/{key}/ask", json={"question": query}).json()
    (reference,) = body["references"]
    assert reference["cited_by"] and "北京研究所" in reference["alias_match"]
    assert model.complete.call_args.args[0].prompt.count("本库别名") == 1


def test_manage_alias_independently(saved):
    client, key, library, ref, fake, _ = saved
    other = client.post("/v1/libraries", json={"name": "other"}).json()["id"]
    sibling = client.app.state.libraries.get(other)
    seed(sibling, "未选")
    before = sibling.revision(), sibling.read_bytes(PATH)
    url = f"/page/libraries/{key}/entities"
    assert "北京研究所" in client.get(url, headers=HEADERS).text
    revision, token = selection(library)
    data = dict(
        revision=revision, pair=token, action="rename_alias", alias="北京研究所", replacement="另一个"
    )

    def submit(status):
        assert client.post(url, headers=HEADERS, data=data, follow_redirects=False).status_code == status

    submit(412)
    data["replacement"] = " "
    submit(422)
    data["replacement"] = "新称"
    submit(303)
    submit(412)
    assert not search(client, key, "北京研究所")["hits"]
    assert search(client, key, "新称")["hits"]
    assert not search(client, other, "新称")["hits"]
    revision, token = selection(library)
    data.update(revision=revision, pair=token, action="remove_alias", alias="新称")
    submit(303)
    first, second = library_decisions(library)
    assert first["status"] == "same" and "saved_aliases" not in first
    assert second["saved_aliases"] == ["另一个"]
    assert not search(client, key, "新称")["hits"]
    answer = client.post(f"/v1/libraries/{key}/ask", json={"question": "新称"}).json()
    assert answer["grounding_status"] == "insufficient_evidence" and answer["model_calls"] == 0
    _, raw = collection_names(key)
    fake.results[raw, "北京研究院"] = [replay(raw, ref.path[4:], 1, 1, 1)]
    assert search(client, key, "北京研究院")["hits"][0]["source_refs"][0]["path"] == ref.path
    assert before == (sibling.revision(), sibling.read_bytes(PATH))


@pytest.mark.parametrize("change", ["delete", "replace", "readd"])
def test_old_evidence_cannot_be_reused(saved, change):
    client, key, library, ref, _, _ = saved
    revision, token = selection(library)
    assert search(client, key, "北京研究所")["hits"]
    old = library.read_bytes(ref.path)
    if change == "replace":
        (library.path / ref.path).write_bytes(old.replace("记录".encode(), "修订".encode()))
        library.sync()
        assert library.read_source(ref.path).body.startswith("修订")
    else:
        library.apply({ref.path: None}, "delete", "deleted")
        if change == "readd":
            library.apply({ref.path: old}, "upload", "same bytes")
    before = library.revision()
    assert not search(client, key, "北京研究所")["hits"]
    data = dict(revision=revision, pair=token, action="remove_alias", alias="北京研究所")
    assert client.post(f"/page/libraries/{key}/entities", headers=HEADERS, data=data).status_code == 412
    assert library.revision() == before


@pytest.mark.parametrize(("short", "long"), [("研究所", "南京研究所"), ("BIR", "BıR")])
def test_match_only_the_requested_occurrences(saved, short, long):
    client, key, library, ref, _, _ = saved
    for index, name in enumerate((short, long)):
        assert (
            save_library_alias(
                library, *selection(library, index), name, authorize=lambda *_: True, approved={ref}
            )
            == "saved"
        )
    assert [name for name, _ in alias_matches(library, short)] == [short]
    reason = f"本库别名「{long}」匹配原称「北京乙院」"
    assert search(client, key, long)["hits"][0]["snippet"] == reason
    body = client.post(f"/v1/libraries/{key}/ask", json={"question": long}).json()
    assert body["references"][0]["alias_match"] == reason
    (hit,) = search(client, key, f"{long}和{short}有什么不同？")["hits"]
    assert hit["snippet"] == reason + f"；本库别名「{short}」匹配原称「北京研究院」"


def test_rename_during_raw_query_uses_actual_read_revision(saved):
    client, key, library, _, fake, _ = saved
    revision, token = selection(library)

    def rename():
        edit_library_alias(library, revision, token, "北京研究所", "新名称")
        return []

    fake.results[collection_names(key)[1], "新名称"] = rename
    (hit,) = search(client, key, "新名称")["hits"]
    assert hit["source_refs"][0]["version"] == revision + 1 == library.revision()


@pytest.mark.parametrize("change", ["remove", "replace", "delete", "direct"])
def test_recheck_after_searching_another_library(saved, change):
    client, key, library, ref, fake, model = saved
    other = client.post("/v1/libraries", json={"name": "other"}).json()["id"]
    sibling = client.app.state.libraries.get(other)
    seed(sibling, "未选对象")
    before = sibling.revision(), sibling.read_bytes(PATH)
    query = "北京研究所"
    if change == "direct":
        raw = collection_names(key)[1]
        path, data = raw_file("direct.md", "北京研究所独立原文".encode(), ingested=date(2026, 1, 1))
        library.apply({path: data}, "upload", "independent direct hit")
        fake.results[raw, query] = [replay(raw, path[4:], 1, 1, 1)]
    revision, token = selection(library)

    def invalidate():
        if change == "delete":
            library.apply({ref.path: None}, "delete", "deleted")
        elif change == "replace":
            source = library.path / ref.path
            source.write_bytes(source.read_bytes().replace("记录".encode(), "改版".encode()))
            library.sync()
        else:
            edit_library_alias(library, revision, token, query, None)
        return []

    fake.results[collection_names(other)[0], query] = invalidate
    body = client.post("/v1/ask", json={"question": query, "library_ids": [key, other]}).json()
    assert library.revision() == revision + 1 and not alias_matches(library, query)
    assert before == (sibling.revision(), sibling.read_bytes(PATH))
    if change == "direct":
        (reference,) = body["references"]
        assert reference["version"] == revision and reference["path"] == path
        assert "本库别名" not in model.complete.call_args.args[0].prompt
    else:
        assert body["grounding_status"] == "insufficient_evidence"
        model.complete.assert_not_called()


def test_withdrawal_blocks_retry_of_old_prompt(saved):
    client, key, library, _, _, model = saved

    def withdraw(request):
        edit_library_alias(library, *selection(library), "北京研究所", None)
        return ModelResponse("invalid", None, {"outcome": "ok"})

    model.complete.side_effect = withdraw
    body = client.post(f"/v1/libraries/{key}/ask", json={"question": "北京研究所"}).json()
    assert body["model_calls"] == model.complete.call_count == 1
    assert body["grounding_status"] == "insufficient_evidence" and not body["references"]


def test_unsynced_source_change_after_layout_blocks_first_call(saved, monkeypatch):
    from lore_library import files_ask

    client, key, library, ref, _, model = saved
    revision = library.revision()
    layout = files_ask._lay_out

    def changed(*args):
        result = layout(*args)
        assert "本库别名" in result[1]
        source = library.path / ref.path
        source.write_bytes(source.read_bytes().replace("记录".encode(), "改版".encode()))
        return result

    monkeypatch.setattr(files_ask, "_lay_out", changed)
    body = client.post(f"/v1/libraries/{key}/ask", json={"question": "北京研究所"}).json()
    assert library.revision() == revision
    assert body["grounding_status"] == "insufficient_evidence"
    model.complete.assert_not_called()


@pytest.mark.parametrize("change", ["control", "edit", "delete", "expire", "retry"])
def test_selected_original_changes_while_checking_next_library(saved, monkeypatch, change):
    from lore_library import files_ask

    client, key, library, ref, _, model = saved
    query = "北京研究所"
    other = client.post("/v1/libraries", json={"name": "other"}).json()["id"]
    sibling = client.app.state.libraries.get(other)
    other_ref = seed(sibling, "旁库")
    assert (
        save_library_alias(
            sibling, *selection(sibling), query, authorize=lambda *_: True, approved={other_ref}
        )
        == "saved"
    )
    path = library.path / ref.path
    revision = library.revision()
    layout, verify = files_ask._lay_out, files_ask.alias_lines
    checks = []
    ready = False

    def mark(*args):
        nonlocal ready
        result = layout(*args)
        ready = True
        return result

    def during_verification(target, question):
        if ready:
            checks.append(target)
            if target is sibling and len(checks) == (4 if change == "retry" else 2):
                if change == "delete":
                    path.unlink()
                elif change == "expire":
                    path.write_bytes(
                        path.read_bytes().replace(b'lore_status: "current"', b'lore_status: "expired"')
                    )
                elif change != "control":
                    path.write_bytes(path.read_bytes().replace("北京研究院".encode(), "修改后机构".encode()))
        return verify(target, question)

    if change == "retry":
        model.complete.return_value = ModelResponse("invalid", None, {"outcome": "ok"})
    monkeypatch.setattr(files_ask, "_lay_out", mark)
    monkeypatch.setattr(files_ask, "alias_lines", during_verification)
    body = client.post("/v1/ask", json={"question": query, "library_ids": [key, other]}).json()
    assert checks == [library, sibling] * (2 if change == "retry" else 1)
    assert library.revision() == revision
    if change == "control":
        assert body["grounding_status"] == "grounded"
        assert model.complete.call_args.args[0].prompt.count("本库别名") == 2
    else:
        assert not alias_matches(library, query)
        assert body["grounding_status"] == "insufficient_evidence" and not body["references"]
    assert body["model_calls"] == model.complete.call_count == int(change in {"control", "retry"})
