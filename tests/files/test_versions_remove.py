"""Removing a source (LL-L8a-2 #148): the rewrite of one article by block, and the remove route.

Real Git in temporary directories, no database, no real model. The main route tests compile with
the scripted model of ``test_wiki_generate``; the search and ask checks use the replayed QMD of
``test_files_search``.
"""

import json
import os
import posixpath
from datetime import date

import pytest
from library_tools import git
from test_ask import ScriptedModel as AskModel
from test_ask import answer_json
from test_files_search import SearchQmd, replay, upload
from test_pdf_extract import HELVETICA, pdf, text
from test_wiki_generate import ATTENDANCE, SLUG, ScriptedModel, plan_reply, write_reply

import lore_library.files_versions as files_versions
from files.files_tools import service
from lore_library import frontmatter
from lore_library.citations import parse_article, verify_article
from lore_library.files_versions import remove_source_from_article

SOURCES = "/v1/libraries/{library_id}/sources"
SOURCE = SOURCES + "/{source_id}"
HISTORY = "/v1/libraries/{library_id}/history"
HISTORY_REVISION = HISTORY + "/{revision}"
REMOVE = SOURCE + "/remove"
A = "raw/articles/a.md"
B = "raw/articles/b.md"


def definition(key, path, quote="全职员工每天工作八小时。"):
    return f'[^{key}]: "{quote}" — [来源](../../{path}#L1)'


def article_text(body, *, sources=(A, B), relations=None, summary="摘要是例外，不动。"):
    fields = {
        "title": "考勤",
        "category": "reference",
        "sources": list(sources),
        "updated": "2026-12-20",
        "summary": summary,
    }
    if relations:
        fields["lore_relations"] = relations
    return "---\n" + frontmatter.dump(fields) + "\n---\n\n" + body


def sources_section(paths):
    return "\n## Sources\n\n" + "\n".join(f"- [{path}](../../{path})" for path in paths) + "\n"


def paired_keys(text):
    article = parse_article(text, "wiki/references")
    markers = [key for _, key in article.markers]
    definitions = [citation.key for citation in article.citations]
    assert sorted(markers) == sorted(definitions)
    return article


# -- remove_source_from_article: one case per block ----------------------------------------------


def test_a_paragraph_with_two_markers_and_an_adjacent_paragraph_go_whole():
    body = (
        "摘要不引用。\n\n"
        "第一段[^k1]和第二段引用[^k2]。\n\n"
        "相邻的一段[^k3]。\n\n"
        "留下的一段[^k4]。\n\n"
        + definition("k1", A)
        + "\n"
        + definition("k2", A)
        + "\n"
        + definition("k3", A)
        + "\n"
        + definition("k4", B)
        + "\n"
        + sources_section([A, B])
    )
    result = remove_source_from_article(article_text(body), A)
    assert "摘要不引用。" in result and "留下的一段[^k4]。" in result
    assert "第一段" not in result and "相邻的一段" not in result
    assert "[^k1]" not in result and "[^k2]" not in result and "[^k3]" not in result
    paired_keys(result)
    fields = frontmatter.load(frontmatter.split(result)[0])
    assert fields["sources"] == [B] and fields["lore_needs_recompile"] == "true"
    assert fields["summary"] == "摘要是例外，不动。"


def test_a_heading_loses_only_the_marker():
    body = (
        "## 标题文字[^k1]\n\n正文[^k2]\n\n"
        + definition("k1", A)
        + "\n"
        + definition("k2", B)
        + "\n"
        + sources_section([A, B])
    )
    result = remove_source_from_article(article_text(body), A)
    assert "## 标题文字\n" in result and "[^k1]" not in result
    assert "正文[^k2]" in result
    paired_keys(result)


def test_a_list_item_with_continuation_and_nested_child_goes_whole():
    body = (
        "- 第一项[^k1]\n"
        "  续行\n"
        "  - 嵌套子项\n"
        "    子项续行\n"
        "- 第二项[^k2]\n\n"
        "段落[^k3]\n\n"
        + definition("k1", A)
        + "\n"
        + definition("k2", B)
        + "\n"
        + definition("k3", B)
        + "\n"
        + sources_section([A, B])
    )
    result = remove_source_from_article(article_text(body), A)
    assert "第一项" not in result and "续行" not in result and "嵌套子项" not in result
    assert "- 第二项[^k2]" in result and "段落[^k3]" in result
    paired_keys(result)


def test_a_block_quote_goes_whole():
    body = (
        "> 引用第一行\n"
        "> 引用第二行[^k1]\n"
        ">\n"
        "> 引用最后一行\n\n"
        "正文[^k2]\n\n" + definition("k1", A) + "\n" + definition("k2", B) + "\n" + sources_section([A, B])
    )
    result = remove_source_from_article(article_text(body), A)
    assert "引用" not in result and "正文[^k2]" in result
    paired_keys(result)


def test_a_table_row_goes_and_the_other_rows_stay():
    body = (
        "| 项目 | 规定 |\n"
        "|---|---|\n"
        "| 年假 | 十天[^k1] |\n"
        "| 病假 | 十五天[^k2] |\n\n"
        "说明[^k3]\n\n"
        + definition("k1", A)
        + "\n"
        + definition("k2", B)
        + "\n"
        + definition("k3", B)
        + "\n"
        + sources_section([A, B])
    )
    result = remove_source_from_article(article_text(body), A)
    assert "年假" not in result and "| 病假 | 十五天[^k2] |" in result
    assert "| 项目 | 规定 |" in result and "|---|" in result
    paired_keys(result)


def test_an_article_without_this_source_comes_back_unchanged():
    body = "正文[^k1]\n\n" + definition("k1", B) + "\n" + sources_section([B])
    original = article_text(body, sources=(B,))
    assert remove_source_from_article(original, A) == original


def test_an_article_with_only_a_sources_line_loses_that_line_and_no_flag():
    body = "正文没有脚注。\n" + sources_section([A, B])
    original = article_text(body, sources=(A, B))
    result = remove_source_from_article(original, A)
    assert "正文没有脚注。" in result
    assert f"- [{A}]" not in result and f"- [{B}]" in result
    fields = frontmatter.load(frontmatter.split(result)[0])
    assert fields["sources"] == [B]
    assert "lore_needs_recompile" not in fields


# -- helpers of the routes -----------------------------------------------------------------------


def make_library(client, name="attendance", title="考勤和休假"):
    response = client.post("/v1/libraries", json={"name": name, "title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload_text(client, library_id, filename, body):
    return upload(client, library_id, filename, body)


def write_sources(client, library_id, bodies):
    return [upload_text(client, library_id, name, body) for name, body in bodies]


def compile_three(client, library_id, model, paths):
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={}).json()
    assert report["status"] == "completed" and report["published"] is True, report
    return report


def source_ids(client, library_id):
    listed = client.get(SOURCES.format(library_id=library_id)).json()["items"]
    return {item["path"]: item["id"] for item in listed}


def remove(client, library_id, source_id, **body):
    return client.post(REMOVE.format(library_id=library_id, source_id=source_id), json=body)


def library_of(client, library_id):
    return client.app.state.libraries.get(library_id)


def clean(library):
    assert git("status", "--porcelain", cwd=library.path).strip() == ""
    assert not any((library.path / ".lore").iterdir())


def load_source(library, path):
    try:
        return library.raw_source(path)
    except Exception:
        return None


@pytest.fixture
def compiled_three(tmp_path, monkeypatch):
    monkeypatch.setattr(files_versions, "today", lambda: date(2026, 7, 15))
    model = ScriptedModel({})
    with service(monkeypatch, tmp_path, model=model) as client:
        library_id = make_library(client)
        paths = [
            upload_text(client, library_id, "attendance.md", ATTENDANCE),
            upload_text(client, library_id, "overtime.md", "加班需要部门负责人批准。\n"),
            upload_text(client, library_id, "leave.md", "请假要提前一天申请。\n"),
        ]
        yield client, library_id, model, paths


# -- the remove route ----------------------------------------------------------------------------


def test_remove_one_of_three_sources_rewrites_the_article(compiled_three):
    client, library_id, model, paths = compiled_three
    compile_three(client, library_id, model, paths)
    library = library_of(client, library_id)
    ids = source_ids(client, library_id)
    article_path = f"wiki/references/{SLUG}.md"
    before_article = library.read_bytes(article_path).decode("utf-8")
    updated = frontmatter.load(frontmatter.split(before_article)[0])["updated"]
    revision_before = library.revision()
    raw_before = library.read_bytes(paths[1]).decode("utf-8")
    source_before = client.get(SOURCE.format(library_id=library_id, source_id=ids[paths[1]])).json()

    response = remove(client, library_id, ids[paths[1]])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revision"] == revision_before + 1
    assert body["source"] == source_before
    assert body["source"]["path"] == paths[1] and body["source"]["id"] == ids[paths[1]]
    assert body["affected_articles"] == [article_path]
    assert body["deleted_articles"] == [] and body["changed_sources"] == []
    assert body["warnings"] == []

    after_article = library.read_bytes(article_path).decode("utf-8")
    assert "加班需要部门负责人批准" not in after_article
    assert "全职员工每天工作八小时。[^k1]" in after_article
    assert "请假要提前一天申请。[^k3]" in after_article
    assert "[^k2]" not in after_article
    fields = frontmatter.load(frontmatter.split(after_article)[0])
    assert fields["sources"] == [paths[0], paths[2]]
    assert fields["lore_needs_recompile"] == "true" and fields["updated"] == updated
    article = parse_article(after_article, "wiki/references")
    assert [citation.key for citation in article.citations] == ["k1", "k3"]
    assert article.sources_section == (paths[0], paths[2])
    assert verify_article(article, lambda path: load_source(library, path)).ok

    assert not (library.path / paths[1]).exists()
    assert client.get(SOURCE.format(library_id=library_id, source_id=ids[paths[1]])).status_code == 404
    page = client.get(HISTORY.format(library_id=library_id), params={"path": paths[1]}).json()
    assert page["exists"] is False
    assert [entry["operation"] for entry in page["commits"]][:2] == ["remove-source", "ingest"]
    old_revision = page["commits"][1]["revision"]
    old = client.get(
        HISTORY_REVISION.format(library_id=library_id, revision=old_revision),
        params={"path": paths[1]},
    ).json()
    assert old["content"] == raw_before
    at_removal = client.get(
        HISTORY_REVISION.format(library_id=library_id, revision=revision_before),
        params={"path": paths[1]},
    ).json()
    assert at_removal["content"] == raw_before
    assert git("log", "-1", "--format=%s", cwd=library.path).strip() == (f"remove-source: {paths[1]} removed")
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").split("\n")
        if line
    ]
    assert all(row.get("path") != paths[1] and row.get("source_id") != ids[paths[1]] for row in rows)
    cites = sorted(row["path"] for row in rows if row["kind"] == "article-cites-source")
    assert cites == sorted([paths[0], paths[2]])
    clean(library)


def test_remove_keeps_a_relation_whose_evidence_still_has_a_key(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(
            client,
            library_id,
            [("a.md", "年假十天。\n"), ("b.md", "病假十五天。\n")],
        )
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        body = (
            "第一段[^k1]。\n\n第二段[^k2]。\n\n第三段[^k3]。\n\n"
            + definition("k1", paths[0], "年假十天。")
            + "\n"
            + definition("k2", paths[1], "病假十五天。")
            + "\n"
            + definition("k3", paths[0], "年假十天。")
            + "\n"
            + sources_section([paths[0], paths[1]])
        )
        relations = [
            {
                "subject": "年假",
                "subject_type": "policy",
                "verb": "applies-to",
                "object": "员工",
                "object_type": "person",
                "evidence": "k1,k2",
            },
            {
                "subject": "年假二",
                "subject_type": "policy",
                "verb": "applies-to",
                "object": "员工",
                "object_type": "person",
                "evidence": "k1,k3",
            },
        ]
        article_path = "wiki/references/leave.md"
        text = article_text(body, sources=(paths[0], paths[1]), relations=relations)
        library.apply({article_path: text.encode()}, "compile", "write article")

        response = remove(client, library_id, ids[paths[0]])
        assert response.status_code == 200, response.text
        after = library.read_bytes(article_path).decode()
        fields = frontmatter.load(frontmatter.split(after)[0])
        assert len(fields["lore_relations"]) == 1
        assert fields["lore_relations"][0]["evidence"] == "k2"
        assert fields["lore_relations"][0]["subject"] == "年假"
        article = parse_article(after, "wiki/references")
        assert [citation.key for citation in article.citations] == ["k2"]
        assert verify_article(article, lambda path: load_source(library, path)).ok
        clean(library)


def test_remove_turns_a_deleted_article_into_text_in_the_other_articles(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(
            client,
            library_id,
            [("leave.md", "全职员工每年享有十天年假。\n"), ("overtime.md", "加班需要部门负责人批准。\n")],
        )
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        leave_article = "wiki/references/annual-leave.md"
        leave_text = article_text(
            "全职员工每年享有十天年假。[^k1]\n\n"
            + definition("k1", paths[0], "全职员工每年享有十天年假。")
            + "\n"
            + sources_section([paths[0]]),
            sources=(paths[0],),
        )
        overview_text = article_text(
            "加班需要部门负责人批准。[^k1]\n\n"
            "关联 [[annual-leave|年假规定]] ([年假规定](../references/annual-leave.md))，"
            "以及 [另一篇](../references/annual-leave.md)。\n\n"
            + definition("k1", paths[1], "加班需要部门负责人批准。")
            + "\n\n## See Also\n\n"
            "- [[annual-leave|年假规定]] ([年假规定](../references/annual-leave.md))\n"
            "- [[attendance-policy|考勤]] ([考勤](../references/attendance-policy.md))\n"
            + sources_section([paths[1]]),
            sources=(paths[1],),
        )
        library.apply(
            {leave_article: leave_text.encode(), "wiki/topics/overview.md": overview_text.encode()},
            "compile",
            "write articles",
        )

        response = remove(client, library_id, ids[paths[0]])
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["deleted_articles"] == [leave_article]
        assert body["affected_articles"] == []
        assert not (library.path / leave_article).exists()
        overview = library.read_bytes("wiki/topics/overview.md").decode("utf-8")
        assert "annual-leave" not in overview
        assert "[[annual-leave|年假规定]]" not in overview
        assert "年假规定" in overview and "另一篇" in overview
        assert "[[attendance-policy|考勤]]" in overview
        article = parse_article(overview, "wiki/topics")
        assert verify_article(article, lambda path: load_source(library, path)).ok
        clean(library)


def test_remove_a_pdf_takes_the_raw_file_original_and_position_map(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        data = pdf(text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"])))
        uploaded = client.post(
            SOURCES.format(library_id=library_id),
            params={"filename": "annual-report.pdf"},
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert uploaded.status_code == 201, uploaded.text
        source = uploaded.json()
        library = library_of(client, library_id)
        digest = source["id"]
        raw_path = library.path / source["path"]
        original = library.path / "lore/originals" / f"{digest}.pdf"
        name = source["path"].rsplit("/", 1)[-1].removesuffix(".md")
        positions = library.path / "lore/sources/papers" / f"{name}.json"
        assert raw_path.exists() and original.exists() and positions.exists()

        response = remove(client, library_id, digest)
        assert response.status_code == 200, response.text
        assert response.json()["source"]["format"] == "pdf"
        assert not raw_path.exists() and not original.exists() and not positions.exists()
        clean(library)


def test_remove_a_source_that_superseded_another_expires_it(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(client, library_id, [("old.md", "旧规定。\n"), ("new.md", "新规定。\n")])
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        expired = client.post(
            SOURCE.format(library_id=library_id, source_id=ids[paths[0]]) + "/expire",
            json={"replaced_by": ids[paths[1]], "valid_until": "2026-06-30", "reason": "换新规定"},
        )
        assert expired.status_code == 200, expired.text

        response = remove(client, library_id, ids[paths[1]])
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["changed_sources"] == [paths[0]]
        fields = frontmatter.load(frontmatter.split(library.read_bytes(paths[0]).decode())[0])
        assert fields["lore_status"] == "expired" and "lore_superseded_by" not in fields
        assert fields["lore_reason"] == "换新规定" and fields["lore_valid_until"] == "2026-06-30"
        clean(library)


def test_remove_a_superseded_source_hands_its_old_source_to_the_current_one(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(
            client,
            library_id,
            [("a.md", "A 规定。\n"), ("b.md", "B 规定。\n"), ("c.md", "C 规定。\n")],
        )
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        first = client.post(
            SOURCE.format(library_id=library_id, source_id=ids[paths[0]]) + "/expire",
            json={"replaced_by": ids[paths[1]], "valid_until": "2026-06-30", "reason": "换新"},
        )
        assert first.status_code == 200, first.text
        second = client.post(
            SOURCE.format(library_id=library_id, source_id=ids[paths[1]]) + "/expire",
            json={"replaced_by": ids[paths[2]]},
        )
        assert second.status_code == 200, second.text

        response = remove(client, library_id, ids[paths[1]])
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["changed_sources"] == sorted([paths[0], paths[2]])
        a_fields = frontmatter.load(frontmatter.split(library.read_bytes(paths[0]).decode())[0])
        assert a_fields["lore_status"] == "superseded"
        assert a_fields["lore_superseded_by"] == ids[paths[2]]
        assert a_fields["lore_reason"] == "换新" and a_fields["lore_valid_until"] == "2026-06-30"
        c_fields = frontmatter.load(frontmatter.split(library.read_bytes(paths[2]).decode())[0])
        assert c_fields["lore_supersedes"] == [ids[paths[0]]]
        clean(library)


def test_remove_is_blocked_when_an_article_cannot_be_read(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(client, library_id, [("a.md", "年假十天。\n"), ("b.md", "病假十五天。\n")])
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        article_path = "wiki/references/leave.md"
        broken = article_text("正文[^k1]。\n\n[^k1]: 写坏了的脚注定义\n", sources=(paths[0], paths[1]))
        library.apply({article_path: broken.encode()}, "compile", "write article")
        revision = library.revision()

        response = remove(client, library_id, ids[paths[0]])
        assert response.status_code == 409, response.text
        body = response.json()
        assert body["type"] == "urn:lorelibrary:problem:remove-blocked"
        assert article_path in body["detail"]
        assert library.revision() == revision
        assert (library.path / paths[0]).exists()
        assert library.read_bytes(article_path).decode() == broken
        clean(library)


def test_remove_is_blocked_when_the_check_gets_worse(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(client, library_id, [("a.md", "年假十天。\n"), ("b.md", "病假十五天。\n")])
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        article_path = "wiki/references/leave.md"
        mixed = article_text(
            "同一段里两个来源[^k1][^k2]。\n\n"
            + definition("k1", paths[0], "年假十天。")
            + "\n"
            + definition("k2", paths[1], "病假十五天。")
            + "\n"
            + sources_section([paths[0], paths[1]]),
            sources=(paths[0], paths[1]),
        )
        library.apply({article_path: mixed.encode()}, "compile", "write article")
        revision = library.revision()

        response = remove(client, library_id, ids[paths[0]])
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert article_path in detail and "citation_key_mismatch" in detail
        assert library.revision() == revision and (library.path / paths[0]).exists()
        clean(library)


def test_remove_succeeds_when_the_article_already_failed_the_same_way(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(client, library_id, [("a.md", "年假十天。\n"), ("b.md", "病假十五天。\n")])
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        article_path = "wiki/references/leave.md"
        hand_broken = article_text(
            "年假段[^k1]。\n\n病假段[^k2]。\n\n"
            + definition("k1", paths[0], "年假十天。")
            + "\n"
            + definition("k2", paths[1], "这句不在来源里。")
            + "\n"
            + sources_section([paths[0], paths[1]]),
            sources=(paths[0], paths[1]),
        )
        library.apply({article_path: hand_broken.encode()}, "compile", "write article")

        response = remove(client, library_id, ids[paths[0]])
        assert response.status_code == 200, response.text
        body = response.json()
        assert any(article_path in warning for warning in body["warnings"])
        assert body["affected_articles"] == [article_path]
        after = library.read_bytes(article_path).decode()
        assert "年假段" not in after and "病假段[^k2]" in after
        clean(library)


def test_remove_keeps_the_reason_out_of_the_files(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        paths = write_sources(client, library_id, [("a.md", "年假十天。\n")])
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        response = remove(client, library_id, ids[paths[0]], reason="不再\n使用")
        assert response.status_code == 200, response.text
        subject = git("log", "-1", "--format=%s", cwd=library.path).strip()
        assert subject == f"remove-source: {paths[0]} removed: 不再 使用"
        for area in ("raw", "wiki", "lore"):
            for path in (library.path / area).rglob("*"):
                if path.is_file():
                    assert "不再" not in path.read_text(encoding="utf-8", errors="ignore")
        clean(library)


# -- search and ask after a removal --------------------------------------------------------------


def test_after_removal_search_and_ask_do_not_show_the_source(tmp_path, monkeypatch):
    fake = SearchQmd()
    model = AskModel()
    with service(monkeypatch, tmp_path, qmd=fake, model=model) as client:
        library_id = make_library(client)
        paths = write_sources(
            client,
            library_id,
            [
                ("leave.md", "全职员工每年享有十天年假，按入职日期折算。\n"),
                ("overtime.md", "加班需要部门负责人批准。\n"),
            ],
        )
        ids = source_ids(client, library_id)
        library = library_of(client, library_id)
        article_path = "wiki/references/attendance-policy.md"
        article = article_text(
            "全职员工每年享有十天年假，按入职日期折算。[^k1]\n\n"
            "加班需要部门负责人批准。[^k2]\n\n"
            + definition("k1", paths[0], "全职员工每年享有十天年假，按入职日期折算。")
            + "\n"
            + definition("k2", paths[1], "加班需要部门负责人批准。")
            + "\n"
            + sources_section([paths[0], paths[1]]),
            sources=(paths[0], paths[1]),
            summary="年假和加班的规定。",
        )
        library.apply({article_path: article.encode()}, "compile", "write article")
        response = remove(client, library_id, ids[paths[0]])
        assert response.status_code == 200, response.text

        wiki_id = str(library.config().get("wiki_id"))
        wiki_collection = f"lib-{wiki_id}"
        raw_collection = f"raw-{wiki_id}"
        # The fake replays the hits of before the removal: a raw hit of the removed source and a
        # Wiki hit of the surviving article.
        fake.results[(wiki_collection, "年假")] = [
            replay(
                wiki_collection,
                "references/attendance-policy.md",
                8,
                1,
                1,
                body="加班需要部门负责人批准。",
            )
        ]
        fake.results[(raw_collection, "年假")] = [
            replay(
                raw_collection,
                paths[0].removeprefix("raw/"),
                2,
                1,
                1,
                body="全职员工每年享有十天年假，按入职日期折算。",
            )
        ]
        fake.results[(wiki_collection, "加班")] = [
            replay(
                wiki_collection,
                "references/attendance-policy.md",
                10,
                1,
                1,
                body="加班需要部门负责人批准。",
            )
        ]
        fake.results[(raw_collection, "加班")] = []

        removed_query = client.post(f"/v1/libraries/{library_id}/search", json={"query": "年假"}).json()
        assert removed_query["hits"], removed_query
        assert all(
            "全职员工每年享有十天年假" not in json.dumps(hit, ensure_ascii=False)
            for hit in removed_query["hits"]
        )
        assert all(ref["path"] != paths[0] for hit in removed_query["hits"] for ref in hit["source_refs"])

        kept_query = client.post(f"/v1/libraries/{library_id}/search", json={"query": "加班"}).json()
        assert kept_query["hits"], kept_query
        hit = kept_query["hits"][0]
        assert hit["document"]["filename"] == article_path
        assert [ref["path"] for ref in hit["source_refs"]] == [paths[1]]
        assert "全职员工每年享有十天年假" not in json.dumps(hit, ensure_ascii=False)

        model.replies = [answer_json("insufficient_evidence", "", "没有足够材料")]
        answer = client.post(f"/v1/libraries/{library_id}/ask", json={"question": "年假有几天？"})
        assert answer.status_code == 200, answer.text
        assert model.requests
        assert "全职员工每年享有十天年假" not in model.requests[0].prompt
        assert all(reference["path"] != paths[0] for reference in answer.json()["references"])
        clean(library)


# -- rule A/B, the fourth item: a real model (GLM), not run by CI ---------------------------------

needs_direct = pytest.mark.skipif(
    os.environ.get("LORE_LIBRARY_TEST_LLM_DIRECT") != "1",
    reason="LORE_LIBRARY_TEST_LLM_DIRECT is not 1: real model calls are off",
)


@needs_direct
@pytest.mark.llm_integration
def test_rule_a_b_remove_b_with_a_real_model(tmp_path, monkeypatch):
    monkeypatch.setattr(files_versions, "today", lambda: date(2026, 7, 15))
    with service(monkeypatch, tmp_path) as client:
        library_id = make_library(client)
        a_path = upload_text(client, library_id, "annual-leave.md", "全职员工每年享有十天年假。\n")
        b_path = upload_text(
            client,
            library_id,
            "new-annual-leave.md",
            "自 2026 年 7 月 1 日起，年假由十天调整为十二天。\n",
        )
        compiled = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={})
        assert compiled.status_code == 200, compiled.text
        report = compiled.json()
        print(
            f"\n[rule-a-b] compile status={report['status']} published={report['published']}"
            f" model_calls={report['model_calls']} model={report['model']}"
            f" duration_s={report['duration_s']}"
            f" articles={[article['path'] for article in report['articles']]}"
        )
        assert report["status"] == "completed" and report["published"] is True, report

        ids = source_ids(client, library_id)
        expired = client.post(
            SOURCE.format(library_id=library_id, source_id=ids[a_path]) + "/expire",
            json={"replaced_by": ids[b_path], "valid_until": "2026-06-30"},
        )
        assert expired.status_code == 200, expired.text

        library = library_of(client, library_id)
        article_path = next(
            record["path"]
            for record in library.articles()
            if set(record["frontmatter"].get("sources") or []) >= {a_path, b_path}
        )
        before = library.read_bytes(article_path).decode("utf-8")
        article = parse_article(before, posixpath.dirname(article_path))
        a_keys = {citation.key for citation in article.citations if citation.path == a_path}
        b_keys = {citation.key for citation in article.citations if citation.path == b_path}
        assert a_keys and b_keys, before
        lines = before.split("\n")
        b_lines = {lines[line - 1].strip() for line, key in article.markers if key in b_keys}
        b_lines.discard("")
        assert b_lines, before

        response = remove(client, library_id, ids[b_path])
        assert response.status_code == 200, response.text
        after = library.read_bytes(article_path).decode("utf-8")
        assert all(line not in after for line in b_lines)
        after_article = parse_article(after, posixpath.dirname(article_path))
        assert {citation.path for citation in after_article.citations} == {a_path}
        after_lines = after.split("\n")
        assert any(
            key in a_keys and "[^" + key + "]" in after_lines[line - 1] for line, key in after_article.markers
        )
        fields = frontmatter.load(frontmatter.split(after)[0])
        assert fields["lore_needs_recompile"] == "true"
        assert a_path in fields["sources"] and b_path not in fields["sources"]
        clean(library)
