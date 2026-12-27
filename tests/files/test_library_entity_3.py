"""#639: decisions belong to the same publication as their cited articles."""

import json

import pytest
from test_wiki_generate import (
    SLUG,
    compiled,  # noqa: F401 - fixture
    generate,
    plan_reply,
    upload_source,
    write_reply,
)

from lore_library.files_candidates import entity_candidates
from lore_library.files_decisions import _judge
from lore_library.files_mentions import Mention, SourceRef
from lore_library.knowledge.llm import ModelError
from lore_library.library_git import LibraryError

PATH = "lore/entity-decisions.json"
LEFT = "北京研究院，市登记处唯一机构代码：BJ-37，项目：星河。"
RIGHT = "北京研究所，市登记处唯一机构代码：BJ-37，项目：星河。"


def prepare(compiled, right=RIGHT, left=LEFT):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    paths.extend(
        upload_source(client, library_id, f"org{i}.md", line + "\n") for i, line in enumerate((left, right))
    )
    reply = json.loads(write_reply(paths))
    reply["aliases"] = ["北京研究院", "北京研究所"]
    reply["citations"][-1]["quote"] = left
    reply["citations"].append(dict(key="k4", path=paths[-1], start_line=1, end_line=1, quote=right))
    reply["body"] += "\n北京研究所。[^k4]\n"
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply)}

    def respond():
        passages = {side: value["passage"] for side, value in json.loads(model.prompts["identity:1"]).items()}
        assert set(passages.values()) == {left, right}
        model.replies["identity:1"] = json.dumps(dict(status="same", **passages))

    model.hand["identity:1"] = respond
    return library


def publish(compiled):
    client, library_id, model, paths = compiled
    report = generate(client, library_id, "all").json()
    assert report["published"], report
    library = client.app.state.libraries.get(library_id)
    return json.loads(library.read_bytes(PATH))["decisions"][0]


def test_published_with_evidence_and_manual_priority(compiled, monkeypatch):
    library = prepare(compiled)
    client, library_id, model, paths = compiled
    originals = [library.read_bytes(path) for path in paths]
    row = publish(compiled)
    assert row["status"] == "same" and row["origin"] == "compile"
    assert {row[side][0]["context"] for side in ("left", "right")} == {LEFT, RIGHT}
    for side in ("left", "right"):
        hit = row[side][0]
        assert hit["line"] == hit["column"] == 1
        assert hit["end_column"] == 6 and hit["citation"] in ("k3", "k4")
        assert hit["source"]["library_id"] == library_id
        assert hit["source"]["version"] and hit["source"]["content_sha256"]
    assert originals == [library.read_bytes(path) for path in paths]
    row.update(origin="human", status="different", reason="人工核对")
    library.apply({PATH: json.dumps({"decisions": [row], "truncated": False}).encode()}, "review", "manual")
    plan = json.loads(model.replies["plan"])
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    model.labels.clear()
    assert publish(compiled) == row
    assert model.labels == ["plan", f"write:{SLUG}"]
    before = library.read_bytes(PATH), library.revision()

    def fail(*args):
        raise LibraryError("dirty-tree")

    monkeypatch.setattr(library, "apply", fail)
    assert not generate(client, library_id, "all").json()["published"]
    assert (library.read_bytes(PATH), library.revision()) == before


@pytest.mark.parametrize(
    ("right", "reason"),
    [
        (RIGHT.replace("市登记处", "省登记处"), "different_registers"),
        (RIGHT.replace("唯一", ""), "insufficient_evidence"),
        (RIGHT.replace("BJ-37", "BJ-370"), "model_disagreement"),
        (RIGHT.replace("研究所", "研究院").replace("BJ-37", "BJ-370"), "conflicting_codes"),
        (RIGHT.replace("星河", "晨曦").replace("研究所", "研究院"), "conflicting_context"),
        (RIGHT.replace("研究所", "研究院").replace("唯一", ""), "insufficient_evidence"),
        (RIGHT.replace("项目：星河", "项目：星河，代码有误"), "insufficient_evidence"),
    ],
)
def test_same_reply_cannot_override_evidence(compiled, right, reason):
    prepare(compiled, right)
    row = publish(compiled)
    assert (row["status"], row["reason"]) == ("pending", reason)
    if reason != "model_disagreement":
        assert "identity:1" not in compiled[2].labels


def test_new_version_requires_new_decision(compiled):
    library = prepare(compiled)
    row = publish(compiled)
    row.update(origin="human", status="different", reason="人工核对")
    library.apply({PATH: json.dumps({"decisions": [row], "truncated": False}).encode()}, "review", "manual")
    _, _, model, paths = compiled
    raw = paths[-1]
    data = library.read_bytes(raw)
    library.apply({raw: None}, "ingest", "remove")
    library.apply({raw: data}, "ingest", "readd")
    plan = json.loads(model.replies["plan"])
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    model.labels.clear()
    updated = publish(compiled)
    assert updated["origin"] == "compile" and updated["status"] == "same"
    assert model.labels[-1] == "identity:1"
    assert len(json.loads(library.read_bytes(PATH))["decisions"]) == 1
    assert library.source_versions()[raw] in {
        updated[side][0]["source"]["version"] for side in ("left", "right")
    }


@pytest.mark.parametrize(
    ("outcome", "status", "reason"),
    [
        ("different", "different", "distinct_unique_codes"),
        ("timeout", "pending", "timeout"),
        ("fabricated", "pending", "invalid_quote"),
        ("malformed", "pending", "invalid_reply"),
    ],
)
def test_model_limits(compiled, outcome, status, reason):
    prepare(compiled, RIGHT.replace("BJ-37", "BJ-370") if outcome == "different" else RIGHT)
    model = compiled[2]

    def respond():
        if outcome == "timeout":
            raise ModelError("timeout", "scripted")
        reply = {side: value["passage"] for side, value in json.loads(model.prompts["identity:1"]).items()}
        reply["status"] = "different" if outcome == "different" else "same"
        if outcome == "fabricated":
            reply["left"] += "伪造"
        model.replies["identity:1"] = "!" if outcome == "malformed" else json.dumps(reply)

    model.hand["identity:1"] = respond
    row = publish(compiled)
    assert (row["status"], row["reason"]) == (status, reason)


def test_near_name_and_explicit_difference():
    source = SourceRef("library", "source", 1, "digest", "raw/a.md")
    names = ("银河天文研究院", "银河天文研究所")
    for sentence, expected in (
        ("银河天文研究院与银河天文研究所合作。", ("pending", "insufficient_evidence")),
        ("银河天文研究院与银河天文研究所是不同机构。", ("different", "explicit_difference")),
    ):
        hits = []
        for name in names:
            offset = sentence.index(name)
            hits.append(Mention(source, name, 1, offset + 1, offset + len(name) + 1, sentence, offset))
        (pair,) = entity_candidates(hits, changed={source}).pairs
        assert pair.reasons == ("near_name:银河天文",)

        def reply(*args, sentence=sentence, **kwargs):
            return json.dumps(dict(status="different", left=sentence, right=sentence))

        assert _judge(pair, reply, "identity:1") == expected


def test_concurrent_review_cannot_be_overwritten(compiled):
    library = prepare(compiled)
    previous = publish(compiled)
    client, library_id, model, _ = compiled
    plan = json.loads(model.replies["plan"])
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    previous.update(origin="human", status="different", reason="人工核对")
    reviewed = json.dumps({"decisions": [previous], "truncated": False}).encode()

    def review():
        library.apply({PATH: reviewed}, "review", "concurrent manual review")

    model.hand["identity:1"] = review
    before = library.revision()
    result = generate(client, library_id, "all").json()
    assert not result["published"] and result["failure_reason"] == "library-changed"
    assert library.revision() == before + 1 and library.read_bytes(PATH) == reviewed
