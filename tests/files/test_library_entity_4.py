"""#640: review published evidence through the personal library page."""

import json
import re

import pytest
from test_library_entity_3 import LEFT, RIGHT, prepare, publish
from test_relations import RELATION, rows_of
from test_wiki_generate import SLUG, compiled, generate  # noqa: F401 - fixture

from lore_library.files_decisions import PATH, library_decisions, prepare_decisions, review_decision
from lore_library.files_mentions import library_mentions
from lore_library.library_git import LibraryError

HOST = {"Host": "localhost"}
SAME = {**HOST, "Sec-Fetch-Site": "same-origin"}


def page(compiled):
    client, library_id, _, _ = compiled
    url = f"/page/libraries/{library_id}/entities"
    response = client.get(url, headers=HOST)
    assert response.status_code == 200, response.text
    return url, response.text


def form(content, action):
    fields = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]+)"', content))
    assert fields.keys() == {"revision", "pair"}
    return {**fields, "action": action}


def submit(client, url, data, status=303, headers=SAME):
    result = client.post(url, headers=headers, data=data, follow_redirects=False)
    assert result.status_code == status, result.text
    return result


def test_review_and_recompile(compiled):
    library = prepare(compiled)
    client, library_id, model, paths = compiled
    key = f"write:{SLUG}"
    reply = json.loads(model.replies[key])
    reply["relations"] = [RELATION]
    model.replies[key] = json.dumps(reply)
    row = publish(compiled)
    assert row["status"] == "same"
    originals = [library.read_bytes(p) for p in paths]
    relations = rows_of(library)
    assert relations
    home = client.get(f"/page/libraries/{library_id}", headers=HOST)
    url, content = page(compiled)
    assert url in home.text
    for text in (LEFT, RIGHT, "同一", "编译", "shared_unique_registration", *paths[-2:]):
        assert text in content
    assert content.count("第 1 行") == 2
    for action, expected, label in (
        ("different", "different", "不同"),
        ("same", "same", "同一"),
        ("withdraw", "pending", "待核"),
    ):
        data = form(content, action)
        submit(client, url, data)
        submit(client, url, data, 412)
        _, content = page(compiled)
        assert label in content and "人工" in content
        current = json.loads(library.read_bytes(PATH))["decisions"][0]
        assert (current["status"], current["origin"]) == (expected, "human")
        assert library_decisions(library) == [current]
        assert current["left"] == row["left"] and current["right"] == row["right"]
    assert current["reason"] == "manual_withdrawal"
    plan = json.loads(model.replies["plan"])
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    model.labels.clear()
    assert publish(compiled) == current
    assert model.labels == ["plan", key]
    assert rows_of(library) == relations
    assert originals == [library.read_bytes(p) for p in paths]
    for name, path in zip(("北京研究院", "北京研究所"), paths[-2:], strict=True):
        hits, _ = library_mentions(library, name)
        assert {hit.source.path for hit in hits if hit.name == name and hit.article is None} == {path}


def test_reject_untrusted_and_stale_forms(compiled):
    library = prepare(compiled)
    row = publish(compiled)
    client, _, _, paths = compiled
    other = client.post("/v1/libraries", json={"name": "other"}).json()["id"]
    sibling = client.app.state.libraries.get(other)
    before = library.revision(), sibling.revision(), library.read_bytes(PATH)
    url, content = page(compiled)
    data = form(content, "different")
    submit(client, url, data, 403, HOST)
    submit(client, url, data, 403, {**HOST, "Sec-Fetch-Site": "cross-site"})
    submit(client, url, dict(data, action="unknown"), 422)
    submit(client, url, dict(data, pair="other"), 412)
    submit(client, f"/page/libraries/{other}/entities", data, 412)
    assert before == (library.revision(), sibling.revision(), library.read_bytes(PATH))
    raw = paths[-1]
    original = library.read_bytes(raw)
    library.apply({raw: None}, "ingest", "remove")
    library.apply({raw: original}, "ingest", "readd")
    submit(client, url, data, 412)
    submit(client, url, dict(data, revision=library.revision()), 412)
    assert json.loads(library.read_bytes(PATH))["decisions"] == [row]
    assert LEFT not in page(compiled)[1] and RIGHT not in page(compiled)[1]


def test_expired_evidence_and_approval_filter(compiled):
    library = prepare(compiled)
    row = publish(compiled)
    client, library_id, _, _ = compiled
    url, content = page(compiled)
    refs = {
        hit.source
        for name in ("全职员工", "加班", "北京研究院", "北京研究所")
        for hit in library_mentions(library, name)[0]
    }
    assert library_decisions(library, approved=refs) == [row]
    assert library_decisions(library, approved=set()) == []
    restricted = {ref for ref in refs if ref.path != row["right"][0]["source"]["path"]}
    assert library_decisions(library, approved=restricted) == []
    before = library.revision(), library.read_bytes(PATH)
    with pytest.raises(LibraryError, match="stale-revision"):
        review_decision(
            library, library.revision(), form(content, "same")["pair"], "different", approved=restricted
        )
    assert before == (library.revision(), library.read_bytes(PATH))
    source = row["right"][0]["source"]["source_id"]
    result = client.post(f"/v1/libraries/{library_id}/sources/{source}/expire", json={})
    assert result.status_code == 200, result.text
    assert library_decisions(library) == []
    assert RIGHT not in page(compiled)[1]
    submit(client, url, form(content, "same"), 412)


def test_complete_escaped_line_and_archived_library(compiled):
    line = RIGHT + "甲" * 80 + "<script>示例</script>"
    library = prepare(compiled, right=line)
    row = publish(compiled)
    assert (row["status"], row["reason"]) == ("pending", "incomplete_context")
    client, library_id, _, _ = compiled
    url, content = page(compiled)
    assert line.replace("<", "&lt;").replace(">", "&gt;") in content
    data = form(content, "same")
    submit(client, url, data)
    assert library_decisions(library)[0]["status"] == "same"
    data = form(page(compiled)[1], "withdraw")
    submit(client, f"/page/libraries/{library_id}/archive", {"revision": data["revision"]})
    submit(client, url, data, 409)
    assert client.get(url, headers=HOST).status_code == 409


@pytest.mark.parametrize(("action", "status"), [("different", "different"), ("withdraw", "pending")])
@pytest.mark.parametrize("change", ["aliases", "version", "revoked"])
def test_manual_review_survives_missing_alias(compiled, action, status, change):
    library = prepare(compiled)
    assert publish(compiled)["status"] == "same"
    client, library_id, model, paths = compiled
    url, content = page(compiled)
    submit(client, url, form(content, action))
    manual = library_decisions(library)[0]
    assert (manual["origin"], manual["status"]) == ("human", status)
    plan = json.loads(model.replies["plan"])
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    key = f"write:{SLUG}"
    original = model.replies[key]
    model.replies[key] = json.dumps(dict(json.loads(original), aliases=[]))
    model.labels.clear()
    result = generate(client, library_id, "all").json()
    assert result["published"], result
    assert library_decisions(library) == []
    assert LEFT not in page(compiled)[1] and RIGHT not in page(compiled)[1]
    assert model.labels == ["plan", key]
    assert json.loads(library.read_bytes(PATH))["decisions"] == [manual]
    if change == "version":
        raw = paths[-1]
        data = library.read_bytes(raw)
        library.apply({raw: None}, "ingest", "remove")
        library.apply({raw: data}, "ingest", "readd")
    elif change == "revoked":
        changes = {}
        prepare_decisions(library, {}, changes, pytest.fail, {"notes": [], "scope": "all"}, approved=set())
        library.apply(changes, "compile", "Revoke source approval")
        assert json.loads(library.read_bytes(PATH))["decisions"] == []
        assert library_decisions(library, approved=set()) == []

    model.replies[key] = original
    model.labels.clear()
    restored = publish(compiled)
    if change == "aliases":
        assert (restored, model.labels) == (manual, ["plan", key])
    else:
        assert (restored["origin"], restored["status"]) == ("compile", "same")
        assert model.labels == ["plan", key, "identity:1"]
        if change == "version":
            assert restored["left"] != manual["left"] or restored["right"] != manual["right"]
    assert library_decisions(library) == [restored]
