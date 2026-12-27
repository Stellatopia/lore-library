"""#637. Verified occurrence pairs, including a temporary library with scripted compilation."""

import json
from dataclasses import replace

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
from lore_library.files_mentions import Mention, SourceRef, library_mentions


def mention(name, text, source, *, kind="org", line=1):
    start = text.index(name)
    ref = SourceRef("a", source, 2, "digest-" + source, source + ".md")
    return Mention(ref, name, line, start + 1, start + len(name) + 1, text, start, entity_type=kind)


def test_changed_sources_and_shared_clues_with_negative_controls():
    old = mention("北京研究院", "🌌北京研究院，机构代码：BJ-37，参与「星河计划」。", "old")
    new = mention("北京研究所", "北京研究所编号BJ-37，参与「星河计划」。", "new")
    other = mention("远山中心", "远山中心参与「星河计划」。", "other")
    domain = mention("南方实验室", "南方实验室，领域：天文。", "domain")
    unrelated = mention("北方实验室", "北方实验室，领域：“天文”。", "unrelated")
    hits = [old, new, other, domain, unrelated]
    result = entity_candidates(hits, changed={new.source})
    assert not result.truncated
    assert [(p.left, p.right) for p in result.pairs] == [
        ((new,), (old,)),
        ((new,), (other,)),
    ]
    assert result.pairs[0].reasons == ("identifier:bj-37", "proper_name:星河计划")
    assert result.pairs[1].reasons == ("proper_name:星河计划",)
    assert entity_candidates(hits, changed=set()).pairs == ()
    assert entity_candidates(hits, changed={replace(new.source, version=1)}).pairs == ()
    assert entity_candidates([domain, unrelated], changed={domain.source}).pairs == ()
    assert entity_candidates(hits, changed={new.source}, limit=1).truncated
    assert not entity_candidates(hits, changed={new.source}, limit=2).truncated
    assert entity_candidates(hits, changed={new.source}, limit=0).truncated
    with pytest.raises(ValueError):
        entity_candidates(hits, changed={new.source}, limit=-1)


def test_explicit_short_name_near_name_and_cross_library_positions():
    full = mention("银河天文观测中心", "银河天文观测中心（以下简称“银观”）成立。", "a")
    short = mention("银观", "🌌银观成立。", "b", kind=None)
    near = mention("银河天文研究院", "银河天文研究院成立。", "c")
    similar = mention("银河天文研究所", "银河天文研究所成立。", "d")
    negative = replace(full, context="银河天文观测中心与银观成立。")
    assert not entity_candidates([negative, short], changed={short.source}).pairs
    result = entity_candidates([full, short, near, similar], changed={short.source, similar.source})
    assert [p.reasons for p in result.pairs] == [("abbreviation:银观",), ("near_name:银河天文",)]
    assert result.pairs[0].right == (full,)
    assert not entity_candidates([near, replace(similar, entity_type="person")], changed={near.source}).pairs
    twin = replace(short, source=replace(short.source, library_id="b"))
    result = entity_candidates([short, twin], changed={short.source, twin.source})
    assert len(result.pairs) == 1 and result.pairs[0].reasons == ("name:银观",)


def test_explicit_alias_excludes_nested_occurrence_and_requires_a_second_position():
    full = mention("北京研究院", "北京研究院（简称北京）", "a")
    nested = replace(full, name="北京", end_column=3)
    short = replace(nested, column=9, end_column=11, context_offset=8)
    assert short.context[short.context_offset : short.context_offset + 2] == short.name
    result = entity_candidates([full, nested, short], changed={full.source})
    assert [(p.left, p.right, p.reasons) for p in result.pairs] == [
        ((nested,), (short,), ("name:北京",)),
        ((full,), (short,), ("abbreviation:北京",)),
    ]


def test_shared_project_and_domain_without_shared_type_only_pairs():
    a = mention("山谷", "山谷，领域：天文，项目：星河。", "a")
    b = mention("海湾", "海湾，领域：天文，项目：星河。", "b")
    c = mention("山峰", "山峰，领域：天文，项目：晨曦。", "c")
    result = entity_candidates([a, b, c], changed={a.source})
    assert [(p.right, p.reasons) for p in result.pairs] == [((b,), ("domain:天文", "proper_name:星河"))]


def test_high_frequency_name_truncates_deterministically():
    hit = mention("苹果", "苹果", "a")
    hits = [replace(hit, line=i) for i in range(1, 501)]
    result = entity_candidates(hits, changed={hit.source}, limit=2)
    assert result.truncated
    assert [p.right[0].line for p in result.pairs] == [2, 3]
    assert entity_candidates(reversed(hits), changed={hit.source}, limit=2) == result


def test_dense_incompatible_bucket_reports_incomplete_screening():
    hits = [mention(f"机构{i}", f"机构{i}，项目：星河。", str(i), kind=f"type-{i}") for i in range(20)]
    result = entity_candidates(hits, changed={m.source for m in hits})
    assert not result.pairs and result.truncated
    result = entity_candidates(hits, changed={hits[0].source})
    assert not result.pairs and not result.truncated


def test_same_name_different_objects_and_repeated_evidence():
    fruit = mention("苹果", "🍎苹果是水果。苹果是公司。", "a", kind="fruit")
    company = replace(fruit, column=8, end_column=10, context_offset=7, entity_type="org")
    assert company.context[company.context_offset : company.context_offset + 2] == company.name
    later = replace(company, line=2)
    hits = [fruit, company, later, fruit, company]
    result = entity_candidates(hits, changed={fruit.source})
    assert [(p.left, p.right, p.reasons) for p in result.pairs] == [
        ((fruit,), (company,), ("name:苹果",)),
        ((fruit,), (later,), ("name:苹果",)),
        ((company,), (later,), ("name:苹果",)),
    ]
    assert entity_candidates(reversed(hits), changed={fruit.source}) == result


def test_compiled_updates_keep_positions_and_relation_evidence(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    text = "🌌北京研究院编号BJ-37，联系小林。"
    raw = upload_source(client, library_id, "old.md", text + "\n")
    paths.append(raw)
    reply = json.loads(write_reply(paths))
    reply["citations"][-1]["quote"] = text
    reply["aliases"] = ["北京研究院"]
    reply["relations"] = [
        {
            "subject": "北京研究院",
            "subject_type": "org",
            "verb": "contacts",
            "object": "小林",
            "object_type": "person",
            "evidence": ["k3"],
        }
    ]
    plan = json.loads(plan_reply(paths))
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    old, errors = library_mentions(library)
    assert not errors
    assert [m.role for m in old] == [None, "subject", "object"]
    assert not entity_candidates(old, changed={old[0].source}).pairs

    new_text = "北京研究所编号BJ-37。"
    new = upload_source(client, library_id, "new.md", new_text + "\n")
    paths.append(new)
    plan["articles"][0].update(action="update", sources=paths)
    reply["aliases"].append("北京研究所")
    reply["citations"].append(dict(key="k4", path=new, start_line=1, end_line=1, quote=new_text))
    reply["body"] += "\n北京研究所编号BJ-37。[^k4]\n"
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id, "all").json()["published"]
    hits, errors = library_mentions(library)
    assert not errors
    changed = {m.source for m in hits if m.source.path == new}
    assert len(changed) == 1
    before = library.revision()
    originals = [library.read_bytes(path) for path in paths]
    result = entity_candidates(hits, changed=changed)
    assert len(result.pairs) == 1
    pair = result.pairs[0]
    assert pair.reasons == ("identifier:bj-37",)
    assert [
        (m.source.path, m.line, m.column, m.end_column, m.context_offset) for m in pair.left + pair.right
    ] == [
        (new, 1, 1, 6, 0),
        (raw, 1, 2, 7, 1),
        (raw, 1, 2, 7, 1),
    ]
    assert [(m.citation, m.relation, m.role) for m in pair.left + pair.right] == [
        ("k4", None, None),
        ("k3", None, None),
        ("k3", 0, "subject"),
    ]
    assert all(m.source.version == library.source_versions()[m.source.path] for m in pair.left + pair.right)
    assert library.revision() == before and [library.read_bytes(p) for p in paths] == originals
    assert generate(client, library_id, "all").json()["published"]
    assert entity_candidates(library_mentions(library)[0], changed=changed) == result
    restricted, failures = library_mentions(library, approved=changed)
    assert any(f.path == raw and f.reason == "not_approved" for f in failures)
    assert not entity_candidates(restricted, changed=changed).pairs
