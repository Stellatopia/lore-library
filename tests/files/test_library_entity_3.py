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
from lore_library.files_decisions import _judge, review_page_data, save_library_alias
from lore_library.files_mentions import Mention, SourceRef, library_mentions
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


def boundary_registration():
    tail = "，市登记处唯一机构代码：BJ-37，项目：星河。"
    tail = tail.replace("BJ-37", "BJ-37" + "A" * (64 - len(tail)))
    assert len(tail) == 64
    return "北京研究院" + tail, "北京研究所" + tail


@pytest.mark.parametrize("suffix", ["", "上句编号为误录，实际编号为BJ-99。"])
def test_registration_at_context_boundary(compiled, suffix):
    left, right = boundary_registration()
    prepare(compiled, right, left + suffix)
    model = compiled[2]

    def respond():
        passages = {side: value["passage"] for side, value in json.loads(model.prompts["identity:1"]).items()}
        assert set(passages.values()) == {left, right}
        model.replies["identity:1"] = json.dumps(dict(status="same", **passages))

    model.hand["identity:1"] = respond
    row = publish(compiled)
    if suffix:
        assert (row["status"], row["reason"]) == ("pending", "incomplete_context")
        assert "identity:1" not in model.labels
    else:
        assert row["status"] == "same"
        assert model.labels[-1] == "identity:1"


@pytest.mark.parametrize("suffix", ["", "上句有误，实为同一机构。"])
def test_explicit_difference_at_context_boundary(compiled, suffix):
    stem = "银河" + "甲" * 52
    first, second = stem + "研究院", stem + "研究所"
    sentence = f"{first}与{second}是不同机构。"
    assert len(sentence) - len(first) == 64
    prepare(compiled, right="其他材料另行登记备案。", left=sentence + suffix)
    model = compiled[2]
    reply = json.loads(model.replies[f"write:{SLUG}"])
    reply["aliases"] = [first, second]
    reply["citations"][-2]["quote"] = f"{first}与{second}"
    reply["body"] = reply["body"].replace("北京研究所。", "其他材料另行登记备案。")
    model.replies[f"write:{SLUG}"] = json.dumps(reply)
    model.hand.pop("identity:1")
    model.replies["identity:1"] = json.dumps(dict(status="different", left=sentence, right=sentence))
    row = publish(compiled)
    if suffix:
        assert (row["status"], row["reason"]) == ("pending", "incomplete_context")
        assert "identity:1" not in model.labels
    else:
        assert row["status"] == "different"


def test_incremental_rechecks_retained_automatic_decisions(compiled):
    left, right = boundary_registration()
    library = prepare(compiled, right, left + "上句编号为误录，实际编号为BJ-99。")
    row = publish(compiled)
    row.update(status="same", reason="shared_unique_registration")
    library.apply({PATH: json.dumps({"decisions": [row], "truncated": False}).encode()}, "compile", "old")
    client, library_id, model, _ = compiled
    new = upload_source(client, library_id, "new.md", "独立材料另行登记备案。\n")
    plan = json.loads(plan_reply([new]))
    plan["articles"][0]["slug"] = "other"
    reply = json.loads(write_reply([new]))
    reply["citations"][0]["quote"] = "独立材料另行登记备案。"
    reply["body"] = "独立材料另行登记备案。[^k1]\n"
    model.replies = {"plan": json.dumps(plan), "write:other": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    retained = json.loads(library.read_bytes(PATH))["decisions"][0]
    assert (retained["status"], retained["reason"]) == ("pending", "incomplete_context")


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


def test_saved_alias_survives_only_the_same_verified_pair(compiled):
    library = prepare(compiled)
    row = publish(compiled)
    revision, [(token, _)], _ = review_page_data(library)
    refs = {SourceRef(**row[side][0]["source"]) for side in ("left", "right")}
    options = dict(authorize=lambda *_: True, approved=refs)
    # The same article also cites two background sources. Partial approval must fail.
    assert save_library_alias(library, revision, token, "京研", **options) == "stale"
    assert library.revision() == revision
    refs.update(hit.source for name in ("全职员工", "加班") for hit in library_mentions(library, name)[0])
    assert save_library_alias(library, revision, token, "京研", **options) == "saved"
    _, _, model, paths = compiled
    plan = json.loads(model.replies["plan"])
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    assert publish(compiled) == dict(row, saved_aliases=["京研"])
    revision, [(token, _)], _ = review_page_data(library)
    raw = paths[-1]
    data = library.read_bytes(raw)
    library.apply({raw: None}, "ingest", "remove")
    library.apply({raw: data}, "ingest", "readd")
    before = library.revision(), library.read_bytes(PATH)
    assert save_library_alias(library, revision, token, "京研", **options) == "stale"
    assert before == (library.revision(), library.read_bytes(PATH))
    updated = publish(compiled)
    assert updated["status"] == "same" and "saved_aliases" not in updated
