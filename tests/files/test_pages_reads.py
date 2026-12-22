"""The read pages added to the library page (LL-205): the backlog, the relations, the index
status and the rebuild, and the full compile from a page.

No database, no real model, no real QMD: the model is scripted, QMD replays its answers, and the
library files are written by hand and committed with ``sync``.
"""

import json
import re

import pytest
from test_files_search import SearchQmd, upload
from test_pages import article_file, definition, hrefs, query_of, raw_file, write
from test_pages_actions import make_client, post
from test_wiki_generate import ATTENDANCE as SOURCE_TEXT
from test_wiki_generate import OVERTIME, SLUG, plan_reply, write_reply
from test_wiki_generate import ScriptedModel as CompileModel

from lore_library.files_index import collection_names

CURRENT = "全职员工每个工作日工作八小时。\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = SearchQmd()
    model = CompileModel({})
    with make_client(tmp_path, monkeypatch, qmd=fake, model=model) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        library = client.app.state.libraries.get(library_id)
        yield client, library_id, library, fake, model


def test_the_library_page_links_the_reads_and_has_the_new_forms(env):
    client, library_id, *_ = env
    response = client.get(f"/page/libraries/{library_id}")
    assert response.status_code == 200, response.text
    page = response.text
    assert "积压清单" in page and "关系" in page and "索引状态" in page
    for name in ("backlog", "relations", "index"):
        assert f'href="/page/libraries/{library_id}/{name}"' in page
    rebuild = re.search(r'<form[^>]*action="/page/libraries/[^"]*/index"[^>]*>', page)
    assert rebuild and "data-waiting" in rebuild[0]
    forms = re.findall(r'<form[^>]*action="[^"]*/compile"[^>]*>', page)
    assert len(forms) == 2
    assert '<input type="hidden" name="scope" value="all">' in page
    assert "全量编译" in page


def seed_backlog(client, library_id, library):
    cited = upload(client, library_id, "attendance.md", SOURCE_TEXT)
    uncovered = upload(client, library_id, "unused.md", "没人引用的规定。\n")
    root = library.path
    write(
        root,
        "raw/articles/2026-12-19-old.md",
        raw_file("过期来源", "2026-12-19", ["旧的规定。"], {"lore_status": "expired"}),
    )
    write(
        root,
        "wiki/topics/flagged.md",
        article_file(
            "待重写的文章",
            "topic",
            [cited],
            ["# 待重写", "", f"{CURRENT}[^k1]"],
            [definition("k1", CURRENT.strip(), "考勤制度", cited, 1)],
            {"lore_needs_recompile": "true"},
        ),
    )
    write(
        root,
        "wiki/topics/stale.md",
        article_file(
            "过时的文章",
            "topic",
            ["raw/articles/2026-12-19-old.md"],
            ["# 过时", "", f"{CURRENT}[^k1]"],
            [definition("k1", CURRENT.strip(), "过期来源", "raw/articles/2026-12-19-old.md", 1)],
        ),
    )
    library.sync()
    return cited, uncovered, "raw/articles/2026-12-19-old.md"


def test_the_backlog_page_lists_the_three_sections(env):
    client, library_id, library, *_ = env
    cited, uncovered, expired = seed_backlog(client, library_id, library)
    response = client.get(f"/page/libraries/{library_id}/backlog")
    assert response.status_code == 200, response.text
    page = response.text
    assert "没覆盖的来源" in page and "待重写的文章" in page and "过时的文章" in page
    paths = {query_of(link).get("path") for link in hrefs(page) if query_of(link).get("path")}
    assert uncovered in paths
    assert "wiki/topics/flagged.md" in paths
    assert "wiki/topics/stale.md" in paths
    assert "没人引用的规定" in page or "unused" in page
    assert "待重写的文章" in page


def test_the_backlog_page_of_an_empty_library_says_none(env):
    client, library_id, *_ = env
    response = client.get(f"/page/libraries/{library_id}/backlog")
    assert response.status_code == 200, response.text
    assert response.text.count('<p class="empty">没有') == 3


def test_the_relations_page_groups_the_kinds_into_tables(env):
    client, library_id, library, *_ = env
    rows = [
        {
            "kind": "article-cites-source",
            "subject": "wiki/topics/a.md",
            "verb": "cites",
            "object": "raw/articles/x.md",
        },
        {"kind": "concept-relation", "subject": "年假", "verb": "相关", "object": "休假"},
    ]
    write(
        library.path,
        "lore/relations.jsonl",
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
    )
    library.sync()
    response = client.get(f"/page/libraries/{library_id}/relations")
    assert response.status_code == 200, response.text
    page = response.text
    assert "文章引用来源" in page and "文章互见" in page and "概念关系" in page and "来源取代" in page
    assert page.count('<tr class="relation-row">') == 2
    assert "raw/articles/x.md" in page
    assert f'href="/page/libraries/{library_id}/view?path=raw%2Farticles%2Fx.md"' not in page
    assert page.count('<p class="empty">没有</p>') == 2


def test_the_relations_page_of_a_library_without_the_file_says_none(env):
    client, library_id, *_ = env
    response = client.get(f"/page/libraries/{library_id}/relations")
    assert response.status_code == 200, response.text
    assert response.text.count('<p class="empty">没有</p>') == 4


def test_the_index_status_page_only_reads(env):
    client, library_id, library, fake, _ = env
    response = client.get(f"/page/libraries/{library_id}/index")
    assert response.status_code == 200, response.text
    assert "qmd" in response.text and "bm25" in response.text
    assert fake.only("update") == []
    assert re.search(r'<form[^>]*action="[^"]*/index"[^>]*data-waiting', response.text)


def test_the_rebuild_index_page_reports_the_duration(env):
    client, library_id, library, fake, _ = env
    response = post(client, f"/page/libraries/{library_id}/index")
    assert response.status_code == 200, response.text
    assert "索引已重建" in response.text
    assert re.search(r"用了 [\d.]+ 秒", response.text)
    assert fake.only("update")
    wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
    assert fake.registered.get(wiki_name)


def test_the_full_compile_reports_the_scope(env):
    client, library_id, *_ = env
    paths = [
        upload(client, library_id, "attendance.md", SOURCE_TEXT),
        upload(client, library_id, "overtime.md", OVERTIME),
    ]
    replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    model = client.app.state.model
    model.replies = dict(replies)
    response = post(client, f"/page/libraries/{library_id}/compile", data={"scope": "all"})
    assert response.status_code == 200, response.text
    assert "范围：全量" in response.text
    survey_count = int(re.search(r"没覆盖的来源：(\d+) 份", response.text)[1])

    model.replies = dict(replies)
    report = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={"scope": "all"}).json()
    assert survey_count == report["survey"]["uncovered"]


def test_the_compile_without_a_scope_stays_incremental(env):
    client, library_id, library, _, model = env
    path = upload(client, library_id, "attendance.md", SOURCE_TEXT)
    model.replies = {"plan": plan_reply([path]), f"write:{SLUG}": write_reply([path])}
    response = post(client, f"/page/libraries/{library_id}/compile")
    assert response.status_code == 200, response.text
    assert "范围：增量" in response.text


def test_a_bogus_scope_is_answered_as_a_page(env):
    client, library_id, *_ = env
    response = post(client, f"/page/libraries/{library_id}/compile", data={"scope": "bogus"})
    assert response.status_code == 422, response.text
    assert "invalid-input" in response.text


def test_a_failed_full_compile_shows_the_reason(env):
    client, library_id, *_ = env
    paths = [
        upload(client, library_id, "attendance.md", SOURCE_TEXT),
        upload(client, library_id, "overtime.md", OVERTIME),
    ]
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["category"] = "essay"
    model = client.app.state.model
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}
    response = post(client, f"/page/libraries/{library_id}/compile", data={"scope": "all"})
    assert response.status_code == 200, response.text
    assert "状态：failed" in response.text
    assert "失败原因" in response.text


def test_the_backlog_page_escapes_the_titles(env):
    client, library_id, library, *_ = env
    upload(client, library_id, "plain.md", "规定。\n")
    write(
        library.path,
        "raw/articles/2026-12-20-evil.md",
        raw_file("<img src=x onerror=alert(1)>", "2026-12-20", ["规定。"]),
    )
    library.sync()
    response = client.get(f"/page/libraries/{library_id}/backlog")
    assert response.status_code == 200, response.text
    assert "<img" not in response.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in response.text
