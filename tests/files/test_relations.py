"""The relations of the compile (LL-L4d #142), over a scripted model: what the front matter holds,
the rebuild of ``lore/relations.jsonl``, the refusal of a relation that does not pass, and the
route that serves the file.

No real model is called; the fixture and the scripted replies come from ``test_wiki_generate``.
"""

import json
from types import SimpleNamespace

from test_wiki_generate import (  # noqa: F401 - the fixture
    SLUG,
    StubNetwork,
    compiled,
    generate,
    one_article_reply,
    plan_reply,
    source_ids,
    write_reply,
)

from files.files_tools import service  # noqa: F401 - the fixture of the tests, imported for pytest
from lore_library import frontmatter
from lore_library.files_compile import _without_blocked_rows
from lore_library.files_relations import canonical_name, relations_bytes, relations_of

RELATION = {
    "subject": "考勤制度",
    "subject_type": "policy",
    "verb": "applies-to",
    "object": "全职员工",
    "object_type": "employee",
    "value": None,
    "unit": None,
    "qualifiers": {},
    "note": None,
    "evidence": ["k1"],
}


def reply_with_relations(paths, relations):
    reply = json.loads(write_reply(paths))
    reply["relations"] = relations
    return json.dumps(reply, ensure_ascii=False)


def rows_of(library):
    data = library.read_bytes("lore/relations.jsonl").decode("utf-8")
    return [json.loads(line) for line in data.split("\n") if line]


def compile_one(client, library_id, model, paths, relations):
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply_with_relations(paths, relations),
    }
    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()
    assert report["status"] == "completed"
    return report


def test_a_relation_reaches_the_header_and_the_jsonl(compiled):
    client, library_id, model, paths = compiled
    revision_before = client.get(f"/v1/libraries/{library_id}").json()["revision"]

    report = compile_one(client, library_id, model, paths, [RELATION])

    assert report["articles"][0]["relations"] == 1
    library = client.app.state.libraries.get(library_id)
    assert library.revision() == revision_before + 1  # the jsonl is part of the same commit
    article = library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")
    assert "lore_relations:" in article
    assert '- subject: "考勤制度"' in article and 'verb: "applies-to"' in article
    assert "value:" not in article and "note:" not in article  # what is null is not written
    assert 'evidence: "k1"' in article
    records = {record["path"]: record for record in library.sources()}
    rows = rows_of(library)
    assert [row["kind"] for row in rows] == [
        "article-cites-source",
        "article-cites-source",
        "concept-relation",
    ]
    assert rows[0] == {
        "kind": "article-cites-source",
        "article": f"wiki/references/{SLUG}.md",
        "n": 0,
        "path": paths[0],
        "source_id": records[paths[0]]["source_id"],
        "source_status": "current",
    }
    assert rows[2] == {
        "kind": "concept-relation",
        "article": f"wiki/references/{SLUG}.md",
        "n": 0,
        "subject": "考勤制度",
        "subject_type": "policy",
        "verb": "applies-to",
        "object": "全职员工",
        "object_type": "employee",
        "evidence": [
            {
                "key": "k1",
                "path": paths[0],
                "start_line": 1,
                "end_line": 1,
                "quote": "全职员工每个工作日工作八小时。",
                "source_id": records[paths[0]]["source_id"],
                "source_status": "current",
            }
        ],
    }
    assert client.get(f"/v1/libraries/{library_id}/relations").json() == {"relations": rows}
    assert client.get(
        f"/v1/libraries/{library_id}/relations", params={"kind": "concept-relation"}
    ).json() == {"relations": [rows[2]]}
    assert client.get(
        f"/v1/libraries/{library_id}/relations", params={"kind": "article-see-also"}
    ).json() == {"relations": []}
    assert client.get(f"/v1/libraries/{library_id}/relations", params={"kind": "nope"}).status_code == 422


def test_the_file_that_is_not_there_is_an_empty_list(compiled):
    client, library_id, model, paths = compiled

    assert client.get(f"/v1/libraries/{library_id}/relations").json() == {"relations": []}


def test_a_relation_that_does_not_pass_is_repaired_once(compiled):
    client, library_id, model, paths = compiled
    bad = [
        {**RELATION, "evidence": []},
        {**RELATION, "evidence": ["k9"]},
        {**RELATION, "verb": "Applies To"},
    ]
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply_with_relations(paths, bad),
        f"write:{SLUG}:repair": reply_with_relations(paths, [RELATION]),
    }

    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    assert report["articles"][0]["relations"] == 1


def test_the_write_prompt_and_its_repair_carry_the_relation_rule_and_example(compiled):
    client, library_id, model, paths = compiled
    bad = [{**RELATION, "evidence": []}]
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply_with_relations(paths, bad),
        f"write:{SLUG}:repair": reply_with_relations(paths, [RELATION]),
    }

    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()

    assert report["status"] == "completed"
    write_prompt = model.prompts[f"write:{SLUG}"]
    assert "citations 的 key 和正文脚注都只用 k 加数字" in write_prompt
    assert "evidence 必须是本篇 citations 里出现过的 key 列表" in write_prompt
    assert "subject、object 是不超过 200 字的非空文本" in write_prompt
    assert '"evidence": ["k1"]' in write_prompt
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "evidence is empty" in repair_prompt
    assert "evidence 必须是本篇 citations 里出现过的 key 列表" in repair_prompt
    assert '"evidence": ["k1"]' in repair_prompt


def test_a_footnote_key_of_another_form_is_told_the_rule_and_repaired(compiled):
    client, library_id, model, paths = compiled
    bad = json.loads(write_reply(paths))
    bad["citations"][0]["key"] = "k18b"
    bad["body"] = bad["body"].replace("[^k1]", "[^k18b]")
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": json.dumps(bad, ensure_ascii=False),
        f"write:{SLUG}:repair": write_reply(paths),
    }

    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "k18b" in repair_prompt
    guidance = repair_prompt.split("# 正确格式", 1)[1]
    assert '"evidence": ["k2"]' in guidance  # the valid key the last reply gave, not k18b
    assert '"k18b"' not in guidance


def test_a_relation_that_never_passes_leaves_the_article_out(compiled):
    client, library_id, model, paths = compiled
    bad = [
        {**RELATION, "evidence": []},
        {**RELATION, "evidence": ["k9"]},
        {**RELATION, "verb": "Applies To", "evidence": ["k1"]},
    ]
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply_with_relations(paths, bad),
        f"write:{SLUG}:repair": reply_with_relations(paths, bad),
    }

    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "none-accepted"
    errors = report["not_accepted"][0]["errors"]
    assert [error["code"] for error in errors] == ["relation-invalid"] * 3
    assert errors[0]["key"] is None  # an empty evidence names no key
    assert errors[1]["key"] == "k9"  # the first key of the evidence
    assert errors[2]["key"] == "k1"  # the verb breaks, and the key still names the evidence


def test_a_verb_outside_the_vocabulary_is_a_deviation_and_no_fault(compiled):
    client, library_id, model, paths = compiled

    report = compile_one(
        client, library_id, model, paths, [{**RELATION, "object_type": "person", "verb": "invents"}]
    )

    assert report["published"] is True
    assert report["vocabulary_deviations"] == [
        {"article": f"wiki/references/{SLUG}.md", "field": "verb", "value": "invents"}
    ]
    library = client.app.state.libraries.get(library_id)
    assert [row["kind"] for row in rows_of(library)][-1] == "concept-relation"


def test_canonical_name_folds_the_width_and_the_case():
    assert canonical_name("Ｍｉｃｒｏｓｏｆｔ") == canonical_name("microsoft") == "microsoft"
    assert canonical_name(" 微软 ") == "微软"


def test_the_rebuild_sees_the_new_state_of_a_raw_header(compiled):
    client, library_id, model, paths = compiled
    compile_one(client, library_id, model, paths, [RELATION])
    library = client.app.state.libraries.get(library_id)
    assert relations_bytes(library, {"config.md": "x"}) is None  # nothing of the two areas: None
    changed = frontmatter.replace(library.read_bytes(paths[0]).decode("utf-8"), {"lore_status": "expired"})

    rows = [
        json.loads(line)
        for line in relations_bytes(library, {paths[0]: changed.encode("utf-8")}).decode("utf-8").split("\n")
        if line
    ]

    by_kind = [row for row in rows if row["kind"] == "article-cites-source" and row["n"] == 0]
    assert by_kind[0]["path"] == paths[0] and by_kind[0]["source_status"] == "expired"


def test_the_rows_of_see_also_and_of_superseding(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"].append(
        {
            "slug": "overtime-rules",
            "action": "create",
            "title": "加班规定",
            "category": "reference",
            "sources": [paths[1]],
            "reason": "新来源",
        }
    )
    overtime_reply = json.dumps(
        {
            "title": "加班规定",
            "summary": "加班的批准和时长。",
            "body": "加班需要部门负责人批准。[^k1]\n",
            "citations": [
                {
                    "key": "k1",
                    "path": paths[1],
                    "start_line": 1,
                    "end_line": 1,
                    "quote": "加班需要部门负责人批准。",
                }
            ],
            "tags": [],
            "aliases": [],
            "confidence": "high",
            "volatility": "warm",
            "see_also": [],
            "source_notes": [],
            "relations": [],
        },
        ensure_ascii=False,
    )
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": reply_with_relations(paths[:1], [RELATION]),
        "write:overtime-rules": overtime_reply,
    }
    # the first article names the other in its See Also, so the other names it back
    with_see_also = json.loads(model.replies[f"write:{SLUG}"])
    with_see_also["see_also"] = [{"slug": "overtime-rules", "note": "加班", "back_note": "考勤的规定"}]
    model.replies[f"write:{SLUG}"] = json.dumps(with_see_also, ensure_ascii=False)

    assert client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()["published"]
    library = client.app.state.libraries.get(library_id)
    rows = rows_of(library)
    see_also = [
        (row["article"], row["n"], row["target"]) for row in rows if row["kind"] == "article-see-also"
    ]
    assert see_also == [
        (f"wiki/references/{SLUG}.md", 0, "wiki/references/overtime-rules.md"),
        ("wiki/references/overtime-rules.md", 0, f"wiki/references/{SLUG}.md"),
    ]

    superseding = (
        f'---\ntitle: "考勤制度（旧）"\nlore_supersedes: "{paths[0]}"\n---\n\n考勤制度（旧）的正文。\n'
    )
    out = relations_bytes(library, {"raw/articles/superseding.md": superseding.encode("utf-8")})
    all_rows = [json.loads(line) for line in out.decode("utf-8").split("\n") if line]
    supersedes = [row for row in all_rows if row["kind"] == "source-supersedes"]
    assert supersedes == [
        {
            "kind": "source-supersedes",
            "path": "raw/articles/superseding.md",
            "supersedes": paths[0],
            "source_status": "current",
        }
    ]


# -- LL-187 #187: a hand-broken article does not stop the rebuild --------------------------------


def test_relations_bytes_skips_the_article_it_cannot_parse(compiled):
    client, library_id, model, paths = compiled
    compile_one(client, library_id, model, paths, [RELATION])
    made = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content="请假要提前一天申请。\n".encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert made.status_code == 201
    new_path = made.json()["path"]
    model.replies = {
        "plan": json.dumps(
            {
                "articles": [
                    {
                        "slug": "leave-policy",
                        "action": "create",
                        "title": "请假规定",
                        "category": "reference",
                        "sources": [new_path],
                        "reason": "新来源",
                    }
                ],
                "drop": [],
                "not_covered": [],
            },
            ensure_ascii=False,
        ),
        "write:leave-policy": one_article_reply(new_path, "请假要提前一天申请。"),
    }
    assert client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()["published"]

    library = client.app.state.libraries.get(library_id)
    bad_path = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(bad_path).decode("utf-8")
    library.apply({bad_path: (text + "\n手改的脚注[^1]\n").encode("utf-8")}, "ingest", "a hand edit")

    skipped = []
    data = relations_bytes(library, {"raw/none.md": None}, skipped=skipped)
    rows = [json.loads(line) for line in data.decode("utf-8").split("\n") if line]
    assert all(row.get("article") != bad_path for row in rows)
    assert any(row.get("article") == "wiki/references/leave-policy.md" for row in rows)
    assert skipped == [bad_path]


def test_relations_of_skips_the_relation_whose_evidence_is_not_text():
    fields = {
        "lore_relations": [
            {
                "subject": "考勤制度",
                "subject_type": "policy",
                "verb": "applies-to",
                "object": "全职员工",
                "object_type": "employee",
                "evidence": "k1,k2",
            },
            {
                "subject": "加班规定",
                "subject_type": "policy",
                "verb": "applies-to",
                "object": "部门负责人",
                "object_type": "role",
                "evidence": ["k1", "k2"],  # a hand edit turned it into a list
            },
        ]
    }

    relations = relations_of(fields)

    assert [relation["subject"] for relation in relations] == ["考勤制度"]
    assert relations[0]["evidence"] == ["k1", "k2"]


def test_a_relation_whose_evidence_is_held_back_is_repaired_away(compiled):
    """A relation that only a pending source supports does not survive the compile (#557): the
    article is repaired to keep the relation that its effective sources back."""
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]]})
    client.app.state.network = SimpleNamespace(service=stub)
    kept = reply_with_relations([paths[0]], [RELATION])
    model.replies = {
        "plan": plan_reply([paths[0]]),
        # the first reply ties the relation to the citation of the pending source
        f"write:{SLUG}": reply_with_relations(paths, [{**RELATION, "evidence": ["k1", "k2"]}]),
        f"write:{SLUG}:repair": kept,
    }

    report = generate(client, library_id).json()

    assert report["published"] is True
    library = client.app.state.libraries.get(library_id)
    rows = rows_of(library)
    assert rows
    assert all(entry["path"] != paths[1] for row in rows for entry in row.get("evidence", []))
    assert all(row.get("path") != paths[1] for row in rows)


def test_the_rows_of_a_held_back_source_are_taken_out_of_the_file():
    """The rebuild reads the whole library, so the file is cleaned of the rows that name a source
    the compile may not publish: a supersede row of a pending raw file, or the citation of an
    article this compile did not touch (#557)."""
    pending, kept_path = "raw/notes/pending.md", "raw/notes/kept.md"
    rows = [
        {"kind": "article-cites-source", "article": "wiki/a/a.md", "n": 0, "path": pending},
        {"kind": "article-cites-source", "article": "wiki/a/a.md", "n": 1, "path": kept_path},
        {"kind": "source-supersedes", "path": pending, "supersedes": "old", "source_status": "current"},
        {
            "kind": "concept-relation",
            "article": "wiki/a/a.md",
            "n": 0,
            "verb": "applies-to",
            "evidence": [
                {"key": "k1", "path": pending},
                {"key": "k2", "path": kept_path},
            ],
        },
    ]
    data = ("\n".join(json.dumps(row) for row in rows) + "\n").encode("utf-8")

    cleaned = _without_blocked_rows(data, {pending})
    hold = [json.loads(line) for line in cleaned.decode("utf-8").split("\n") if line]

    assert [row["kind"] for row in hold] == ["article-cites-source"]
    # the relation loses its row with its pending evidence: it is not rebuilt from a partial basis
