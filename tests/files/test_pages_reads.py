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
from test_wiki_generate import (
    OVERTIME,
    SLUG,
    one_article_reply,
    plan_reply,
    shown_chars_of,
    two_article_plan,
    write_reply,
)
from test_wiki_generate import ScriptedModel as CompileModel

from lore_library.files_index import collection_names, read_state
from lore_library.knowledge.llm import ModelError
from lore_library.page import views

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


FLAGGED_ARTICLE = "wiki/references/flagged.md"


def seed_flagged_article(client, library_id, library):
    cited = upload(client, library_id, "attendance.md", SOURCE_TEXT)
    write(
        library.path,
        FLAGGED_ARTICLE,
        article_file(
            "待重写",
            "reference",
            [cited],
            ["# 待重写", "", f"{CURRENT}[^k1]"],
            [definition("k1", CURRENT.strip(), "考勤制度", cited, 1)],
            {"lore_needs_recompile": "true"},
        ),
    )
    library.sync()
    return cited


def update_flagged_plan(source):
    return json.dumps(
        {
            "articles": [
                {
                    "slug": "flagged",
                    "action": "update",
                    "title": "待重写",
                    "category": "reference",
                    "sources": [source],
                    "reason": "待重写",
                }
            ],
            "drop": [],
            "not_covered": [],
        },
        ensure_ascii=False,
    )


def test_the_backlog_shows_the_failure_reason_and_drops_the_completed_article(env):
    client, library_id, library, fake, model = env
    cited = seed_flagged_article(client, library_id, library)
    model.replies = {
        "plan": update_flagged_plan(cited),
        "write:flagged": one_article_reply(cited, "这句引文不在来源里。"),
        "write:flagged:repair": one_article_reply(cited, "还是不对的一句。"),
    }
    compiled = post(client, f"/page/libraries/{library_id}/compile")
    assert compiled.status_code == 200, compiled.text
    assert "quote_not_found" in compiled.text

    page = client.get(f"/page/libraries/{library_id}/backlog")
    assert page.status_code == 200, page.text
    assert "quote_not_found: the quote is not in the cited lines" in page.text

    model.replies = {"plan": update_flagged_plan(cited), "write:flagged": write_reply([cited])}
    compiled = post(client, f"/page/libraries/{library_id}/compile")
    assert compiled.status_code == 200, compiled.text
    assert "completed" in compiled.text
    page = client.get(f"/page/libraries/{library_id}/backlog")
    assert page.status_code == 200, page.text
    assert "quote_not_found" not in page.text
    assert not any(query_of(link).get("path") == FLAGGED_ARTICLE for link in hrefs(page.text))
    assert page.text.count('<p class="empty">没有</p>') == 3


def test_the_backlog_shows_the_compile_reason_for_an_uncovered_source(env):
    client, library_id, library, fake, model = env
    uncovered = upload(client, library_id, "unused.md", "没人引用的规定。\n")
    before = client.get(f"/page/libraries/{library_id}/backlog")
    assert before.status_code == 200, before.text
    assert "报告里没有记" in before.text
    model.replies = {
        "plan": json.dumps(
            {
                "articles": [],
                "drop": [],
                "not_covered": [{"path": uncovered, "reason": "打算以后单独写"}],
            },
            ensure_ascii=False,
        )
    }
    compiled = post(client, f"/page/libraries/{library_id}/compile")
    assert compiled.status_code == 200, compiled.text
    page = client.get(f"/page/libraries/{library_id}/backlog")
    assert page.status_code == 200, page.text
    assert "打算以后单独写" in page.text
    assert "报告里没有记" not in page.text


def test_the_backlog_shows_a_plan_fault_for_the_article_it_names(env):
    client, library_id, library, fake, model = env
    seed_flagged_article(client, library_id, library)
    model.replies = {"plan": json.dumps({"articles": [], "drop": [], "not_covered": []}, ensure_ascii=False)}
    compiled = post(client, f"/page/libraries/{library_id}/compile")
    assert compiled.status_code == 200, compiled.text
    assert "compile-plan-invalid" in compiled.text
    page = client.get(f"/page/libraries/{library_id}/backlog")
    assert page.status_code == 200, page.text
    assert "flagged-article-missing: flagged" in page.text


@pytest.mark.parametrize(
    ("page", "marker", "empty_count"),
    [("backlog", '<p class="empty">没有', 3), ("relations", '<p class="empty">没有</p>', 4)],
    ids=["backlog", "relations"],
)
def test_an_empty_library_page_says_none(env, page, marker, empty_count):
    client, library_id, *_ = env
    response = client.get(f"/page/libraries/{library_id}/{page}")
    assert response.status_code == 200, response.text
    assert response.text.count(marker) == empty_count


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


def test_the_index_status_page_only_reads(env):
    client, library_id, library, fake, _ = env
    response = client.get(f"/page/libraries/{library_id}/index")
    assert response.status_code == 200, response.text
    assert "qmd" in response.text and "bm25" in response.text
    assert "QMD：可用" in response.text
    assert "索引：缺失" in response.text
    assert "上次成功更新：没有" in response.text
    assert "索引落后了" in response.text and "索引是最新的" not in response.text
    assert fake.only("update") == []
    assert re.search(r'<form[^>]*action="[^"]*/index"[^>]*data-waiting', response.text)


def test_the_index_status_page_after_a_build_shows_the_update_time(env):
    client, library_id, *_ = env
    rebuilt = post(client, f"/page/libraries/{library_id}/index")
    assert rebuilt.status_code == 200, rebuilt.text
    assert "QMD：可用" in rebuilt.text
    assert "索引：已建过" in rebuilt.text
    assert "上次成功更新：没有" not in rebuilt.text
    response = client.get(f"/page/libraries/{library_id}/index")
    assert "索引是最新的" in response.text


def test_the_index_status_page_says_when_qmd_is_stopped(env):
    client, library_id, library, fake, _ = env
    fake.available = False
    response = client.get(f"/page/libraries/{library_id}/index")
    assert response.status_code == 200, response.text
    assert "QMD：不可用" in response.text
    assert "索引：缺失" not in response.text
    library_page = client.get(f"/page/libraries/{library_id}")
    assert library_page.status_code == 200, library_page.text
    assert "QMD：不可用" in library_page.text


def test_the_library_page_index_area_shows_qmd_availability(env):
    client, library_id, *_ = env
    page = client.get(f"/page/libraries/{library_id}")
    assert page.status_code == 200, page.text
    assert "QMD：可用" in page.text
    assert "索引：缺失" in page.text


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
    assert "检索索引：没执行" in response.text
    assert "检索索引：已更新" not in response.text


def test_the_compile_page_explains_where_a_failed_write_stopped_and_how_to_recover(env):
    client, library_id, _, _, model = env
    paths = [
        upload(client, library_id, "attendance.md", SOURCE_TEXT),
        upload(client, library_id, "overtime.md", OVERTIME),
    ]

    def fail():
        raise ModelError("runtime-unavailable", "timed out after 1 s")

    model.replies = {
        "plan": json.dumps(two_article_plan(paths), ensure_ascii=False),
        f"write:{SLUG}": write_reply([paths[0]]),
    }
    model.hand = {"write:overtime-rules": fail}
    response = post(client, f"/page/libraries/{library_id}/compile", data={"scope": "all"})
    assert response.status_code == 200, response.text
    page = response.text
    assert "失败原因" in page
    assert page.index("失败原因") < page.index("第 2 篇")
    assert "第 2 篇" in page and "共 2 篇" in page
    assert "overtime-rules" in page
    assert "失败前已通过校验 1 篇" in page
    assert "稍后重新发起编译" in page
    assert "LORE_LIBRARY_MODEL_TIMEOUT_S" in page


def test_the_compile_page_explains_a_not_covered_source_over_the_limit(env, monkeypatch):
    client, library_id, library, _, model = env
    paths = [
        upload(client, library_id, "attendance.md", SOURCE_TEXT),
        upload(client, library_id, "overtime.md", OVERTIME),
    ]
    paper = upload(
        client,
        library_id,
        "paper.md",
        "".join(f"论文第{number}段。" + "字" * 20 + "\n" for number in range(1, 10)),
    )
    limit = shown_chars_of(library, paths)
    assert shown_chars_of(library, [paper]) > limit
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(limit))
    plan = json.loads(plan_reply(paths))
    plan["not_covered"] = [{"path": paper, "reason": "论文不可拆分，无法与其他来源合并"}]
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(paths),
    }
    response = post(client, f"/page/libraries/{library_id}/compile", data={"scope": "all"})
    assert response.status_code == 200, response.text
    page = response.text
    assert paper in page
    assert "超过单篇上限" in page and str(limit) in page
    assert "拆成几份" in page and "LORE_LIBRARY_COMPILE_INPUT_CHARS" in page

    direct = views.compile_result_page(
        "handbook",
        {
            "status": "completed",
            "articles": [],
            "survey": {},
            "failure_reason": "runtime-unavailable",
            "notes": [
                "not a note",
                {"code": "source-too-large", "detail": 3},
                {"code": "run-record-failed", "detail": "别的说明不展示"},
                {"code": "source-too-large", "detail": "<b>拆开</b>"},
            ],
        },
    )
    assert direct.index("失败原因") < direct.index("&lt;b&gt;拆开&lt;/b&gt;")
    assert "<b>拆开</b>" not in direct
    assert "别的说明不展示" not in direct


def compile_two_sources(client, library_id, model):
    paths = [
        upload(client, library_id, "attendance.md", SOURCE_TEXT),
        upload(client, library_id, "overtime.md", OVERTIME),
    ]
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": write_reply(paths),
    }
    return post(client, f"/page/libraries/{library_id}/compile", data={"scope": "all"})


def registered_wiki(library, fake):
    wiki_name, _ = collection_names(library.config().get("wiki_id"))
    fake.registered[wiki_name] = str((library.path / "wiki").resolve())


def test_the_compile_page_says_the_index_was_updated_once_the_update_ran(env):
    client, library_id, library, fake, model = env
    registered_wiki(library, fake)
    response = compile_two_sources(client, library_id, model)
    assert response.status_code == 200, response.text
    assert "检索索引：已更新" in response.text
    assert fake.only("update")


def test_the_first_compile_registers_both_collections_and_leaves_the_index_current(env):
    client, library_id, library, fake, model = env
    response = compile_two_sources(client, library_id, model)
    assert response.status_code == 200, response.text
    assert "检索索引：已更新" in response.text
    assert "检索索引：没执行" not in response.text
    assert len(fake.only("update")) == 1
    wiki_name, raw_name = collection_names(library.config().get("wiki_id"))
    assert fake.registered == {
        wiki_name: str((library.path / "wiki").resolve()),
        raw_name: str((library.path / "raw").resolve()),
    }
    recorded = read_state(client.app.state.qmd_home)
    assert set(recorded) == {wiki_name, raw_name}
    assert recorded[wiki_name]["count"] == 6
    assert recorded[raw_name]["count"] == 8
    for name, layer in ((wiki_name, "wiki"), (raw_name, "raw")):
        assert recorded[name]["path"] == str((library.path / layer).resolve())
        assert set(recorded[name]) == {"path", "tree", "count", "max_mtime", "dirty", "updated_at"}
        assert recorded[name]["dirty"] is False
    index = client.get(f"/v1/libraries/{library_id}/index")
    assert index.status_code == 200, index.text
    body = index.json()
    assert body["current"] is True
    assert body["built"] is True
    assert body["health"] == "available"
    assert body["wiki_files"] == 6
    assert body["raw_files"] == 8
    assert body["dirty"] is False
    assert body["last_updated_at"] == max(recorded[wiki_name]["updated_at"], recorded[raw_name]["updated_at"])


def test_the_compile_page_says_the_index_failed_when_the_update_fails(env):
    client, library_id, library, fake, model = env
    registered_wiki(library, fake)
    fake.fail_update = True
    response = compile_two_sources(client, library_id, model)
    assert response.status_code == 200, response.text
    assert "检索索引：失败" in response.text
    assert "检索索引：已更新" not in response.text
    assert read_state(client.app.state.qmd_home) == {}


def test_the_compile_page_says_the_index_failed_when_qmd_is_stopped(env):
    client, library_id, library, fake, model = env
    fake.available = False
    response = compile_two_sources(client, library_id, model)
    assert response.status_code == 200, response.text
    assert "检索索引：失败" in response.text
    assert "检索索引：没执行" not in response.text
    assert fake.only("update") == []


def test_the_compile_page_of_an_empty_library_says_nothing_was_updated(env):
    client, library_id, *_ = env
    response = post(client, f"/page/libraries/{library_id}/compile")
    assert response.status_code == 200, response.text
    assert "写了 0 篇" in response.text
    assert "检索索引：没执行" in response.text
    assert "检索索引：已更新" not in response.text


def test_a_compile_report_without_an_index_status_does_not_claim_an_update():
    page = views.compile_result_page("handbook", {"status": "completed", "articles": [], "survey": {}})
    assert "检索索引：没执行" in page
    assert "检索索引：已更新" not in page
    updated = views.compile_result_page(
        "handbook", {"status": "completed", "articles": [], "survey": {}, "index_status": "updated"}
    )
    assert "检索索引：已更新" in updated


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


# -- the page and the API compile through the same function -------------------------------------


def scenario_replies(scenario, paths):
    if scenario == "normal":
        return {
            "plan": plan_reply(paths),
            f"write:{SLUG}": write_reply(paths),
        }
    if scenario == "partial":
        return {
            "plan": json.dumps(two_article_plan(paths), ensure_ascii=False),
            f"write:{SLUG}": write_reply([paths[0]]),
            "write:overtime-rules": one_article_reply(paths[1], "这句引文不在来源里。"),
            "write:overtime-rules:repair": one_article_reply(paths[1], "还是不对的一句。"),
        }
    if scenario == "failed":
        plan = json.loads(plan_reply(paths))
        plan["articles"][0]["category"] = "essay"
        return {"plan": json.dumps(plan, ensure_ascii=False)}
    raise AssertionError(scenario)


def persisted_files(library):
    """The files a compile leaves, without the random wiki id, the commit hashes of log.md and
    the Git store of the library itself."""
    files = {}
    for path in sorted(library.path.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(library.path).as_posix()
        if relative == "config.md" or relative.startswith(".git/"):
            continue
        data = path.read_bytes()
        if relative == "log.md":
            data = re.sub(rb"previous [0-9a-f]{40}", b"previous <commit>", data)
        files[relative] = data
    return files


def comparable_report(report):
    return {
        key: value
        for key, value in report.items()
        if key
        not in {
            "kind",
            "started_at",
            "ended_at",
            "calls",
            "run_id",
            "duration_s",
            "commit",
            "library_id",
        }
    }


def run_compile_entry(tmp_path, monkeypatch, entry, scenario):
    base = tmp_path / entry
    base.mkdir()
    model = CompileModel({})
    with make_client(base, monkeypatch, qmd=SearchQmd(), model=model) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        paths = [
            upload(client, library_id, "attendance.md", SOURCE_TEXT),
            upload(client, library_id, "overtime.md", OVERTIME),
        ]
        model.replies = scenario_replies(scenario, paths)
        if entry == "page":
            answer = post(client, f"/page/libraries/{library_id}/compile")
            response = None
        else:
            answer = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={})
            response = answer.json() if answer.status_code == 200 else None
        assert answer.status_code == 200, answer.text
        library = client.app.state.libraries.get(library_id)
        records = sorted((client.app.state.runtime_dir / "runs").glob("compile-*.json"))
        assert len(records) == 1
        record = json.loads(records[0].read_text(encoding="utf-8"))
        return response, record, persisted_files(library)


@pytest.mark.parametrize("scenario", ["normal", "partial", "failed"])
def test_page_and_api_compile_leave_the_same_report_and_files(tmp_path, monkeypatch, scenario):
    api_response, api_record, api_files = run_compile_entry(tmp_path, monkeypatch, "api", scenario)
    _, page_record, page_files = run_compile_entry(tmp_path, monkeypatch, "page", scenario)

    assert comparable_report(api_response) == comparable_report(page_record)
    assert comparable_report(api_record) == comparable_report(page_record)
    assert api_record["calls"] == page_record["calls"]
    assert api_files == page_files


def test_page_and_api_refuse_a_bad_scope_with_the_same_problem(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, qmd=SearchQmd(), model=CompileModel({})) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        page = post(client, f"/page/libraries/{library_id}/compile", data={"scope": "bogus"})
        api = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={"scope": "bogus"})

    assert page.status_code == api.status_code == 422
    assert "invalid-input" in page.text
    assert api.json()["type"].endswith("invalid-input")


def test_page_and_api_report_the_same_model_error(tmp_path, monkeypatch):
    monkeypatch.setenv("LORE_LIBRARY_MODEL", "zhipuai-coding-plan/glm-5.4")
    monkeypatch.setenv("LORE_LIBRARY_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("LORE_LIBRARY_TOKEN_COMMAND", "/bin/echo not-a-key")
    monkeypatch.setenv("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "40000")
    seen = {}
    for entry in ("api", "page"):
        base = tmp_path / entry
        base.mkdir()
        with make_client(base, monkeypatch, qmd=SearchQmd()) as client:
            library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
            upload(client, library_id, "attendance.md", SOURCE_TEXT)
            if entry == "page":
                answer = post(client, f"/page/libraries/{library_id}/compile")
                assert answer.status_code == 200, answer.text
                assert "runtime-unavailable" in answer.text
                response = None
            else:
                answer = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={})
                assert answer.status_code == 200, answer.text
                response = answer.json()
            records = sorted((client.app.state.runtime_dir / "runs").glob("compile-*.json"))
            assert len(records) == 1
            seen[entry] = (
                response,
                json.loads(records[0].read_text(encoding="utf-8")),
            )

    api_response, api_record = seen["api"]
    _, page_record = seen["page"]
    assert comparable_report(api_response) == comparable_report(page_record)
    assert comparable_report(api_record) == comparable_report(page_record)
    assert api_record["status"] == page_record["status"] == "failed"
    assert api_record["failure_reason"] == page_record["failure_reason"] == "runtime-unavailable"
