"""Reading the Wiki and the backlog under the ``files`` storage (LL-L4b-1): ``GET .../wiki``,
``GET .../wiki/{filename}`` and ``GET .../wiki/backlog``.

The library of a test is written by hand, raw files and articles with footnotes as the citation
design lays them out; nothing is compiled. Real Git in a temporary directory, no database, no
model.
"""

import json
from dataclasses import replace

import jsonschema
import pytest
from library_tools import git

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest
from lore_library import files_compile, frontmatter
from lore_library.files_source_reading import read_source
from lore_library.source_view import ReadingGap

ITEM = "/v1/libraries/{library_id}"
WIKI = ITEM + "/wiki"

HOURS = "全职员工每个工作日工作八小时。"
RAW1 = "raw/articles/2026-12-20-attendance.md"
RAW2 = "raw/papers/2026-12-21-report.md"
RAW3 = "raw/notes/2026-12-21-memo.md"

RAW1_BODY = ("# 考勤制度", "", HOURS, "工作时间：上午九点到下午六点。")
RAW2_BODY = ("# 年度报告", "", "第一页的数据。")
RAW3_BODY = ("# 备忘", "", "一条没有写成文章的记录。")


def raw_file(title, ingested, body, more=None):
    fields = {"title": title, "ingested": ingested, **(more or {})}
    return f"---\n{frontmatter.dump(fields)}\n---\n\n" + "\n".join(body) + "\n"


def article_file(directory, title, sources, body, definitions, more=None):
    fields = {
        "title": title,
        "category": "topic" if "topics" in directory else "reference",
        "sources": sources,
        "summary": f"{title}的摘要。",
        "tags": ["hr"],
        "updated": "2026-12-20",
        **(more or {}),
    }
    return (
        f"---\n{frontmatter.dump(fields)}\n---\n\n" + "\n".join(body) + "\n\n" + "\n".join(definitions) + "\n"
    )


def definition(key, quote, title, source, first, last=None):
    target = f"../../{source}#L{first}" + (f"-L{last}" if last else "")
    return f'[^{key}]: "{quote}" — [{title}]({target})'


def made(client, name="handbook"):
    response = client.post("/v1/libraries", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def seeded(client):
    """A library whose files are written by hand and committed: three raw sources, four articles,
    one without a footnote and one the front matter of which cannot be read."""
    made(client)
    library = client.app.state.libraries.get(client.app.state.hub.libraries("active")[0][0]["id"])
    root = library.path
    (root / "raw/articles").mkdir(parents=True, exist_ok=True)
    (root / "raw/papers").mkdir(parents=True, exist_ok=True)
    (root / "raw/notes").mkdir(parents=True, exist_ok=True)
    (root / "wiki/references").mkdir(parents=True, exist_ok=True)
    (root / "wiki/topics").mkdir(parents=True, exist_ok=True)
    (root / "wiki/concepts").mkdir(parents=True, exist_ok=True)
    (root / RAW1).write_text(raw_file("考勤制度", "2026-12-20", RAW1_BODY), encoding="utf-8")
    (root / RAW2).write_text(
        raw_file("年度报告", "2026-12-21", RAW2_BODY, {"lore_status": "expired"}), encoding="utf-8"
    )
    (root / RAW3).write_text(raw_file("备忘", "2026-12-21", RAW3_BODY), encoding="utf-8")
    (root / "wiki/references/attendance.md").write_text(
        article_file(
            "references",
            "考勤制度",
            [RAW1],
            ["# 考勤制度", "", f"{HOURS}[^k1]"],
            [definition("k1", HOURS, "考勤制度", RAW1, 3)],
        ),
        encoding="utf-8",
    )
    (root / "wiki/topics/stale-old.md").write_text(
        article_file(
            "topics",
            "旧规定",
            [RAW2],
            ["# 旧规定", "", "第一页的数据。[^k1]"],
            [definition("k1", "第一页的数据。", "年度报告", RAW2, 2)],
        ),
        encoding="utf-8",
    )
    (root / "wiki/topics/stale-marked.md").write_text(
        article_file(
            "topics",
            "旧规定的注记",
            [RAW2],
            ["# 旧规定的注记", "", "第一页的数据。[^k1]"],
            [definition("k1", "第一页的数据。", "年度报告", RAW2, 2)],
            {"lore_stale_sources": [RAW2]},
        ),
        encoding="utf-8",
    )
    (root / "wiki/topics/flagged.md").write_text(
        article_file(
            "topics",
            "待重写",
            [RAW1],
            ["# 待重写", "", f"{HOURS}[^k1]"],
            [definition("k1", HOURS, "考勤制度", RAW1, 3)],
            {"lore_needs_recompile": "true"},
        ),
        encoding="utf-8",
    )
    (root / "wiki/concepts/no-cite.md").write_text(
        article_file("concepts", "无脚注", [], ["# 无脚注", "", "一条记录。"], []),
        encoding="utf-8",
    )
    (root / "wiki/concepts/broken.md").write_text("---\n: :\n---\n\n正文。\n", encoding="utf-8")
    library.sync()
    return library


def seeded_id(client):
    seeded(client)
    return client.app.state.hub.libraries("active")[0][0]["id"]


# ---- the backlog -----------------------------------------------------------------------------


def test_the_three_lists_are_computed(files_client):
    library_id = seeded_id(files_client)
    response = files_client.get(WIKI.format(library_id=library_id) + "/backlog")
    assert response.status_code == 200
    backlog = response.json()
    # RAW2 is expired: an expired source is nobody's to cover; only RAW3 is never cited.
    assert backlog["uncovered"] == [{"path": RAW3, "title": "备忘", "type": "notes"}]
    assert [entry["slug"] for entry in backlog["flagged"]] == ["flagged"]
    assert [entry["slug"] for entry in backlog["stale"]] == ["stale-old"]
    assert sorted(backlog["warnings"]) == ["wiki/concepts/broken.md", "wiki/concepts/no-cite.md"]


def test_a_hand_edit_of_a_front_matter_is_counted_without_a_commit(files_client):
    library_id = seeded_id(files_client)
    library = client_library(files_client)
    path = library.path / "wiki/references/attendance.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("updated: ", 'lore_needs_recompile: "true"\nupdated: '),
        encoding="utf-8",
    )
    response = files_client.get(WIKI.format(library_id=library_id) + "/backlog")
    assert "attendance" in [entry["slug"] for entry in response.json()["flagged"]]
    status = git("status", "--porcelain", cwd=library.path)
    assert "wiki/references/attendance.md" in status  # the hand edit is still not committed


def test_a_recorded_stale_source_that_is_no_longer_stale_keeps_the_article_stale(files_client):
    """The third case of the acceptance: ``lore_stale_sources`` lists one source more than the
    statuses say now — an extra one that has been un-expired — so the article is still stale."""
    library_id = seeded_id(files_client)
    library = client_library(files_client)
    (library.path / "wiki/topics/stale-extra.md").write_text(
        article_file(
            "topics",
            "注记两份",
            [RAW2],
            ["# 注记两份", "", "第一页的数据。[^k1]"],
            [definition("k1", "第一页的数据。", "年度报告", RAW2, 2)],
            {"lore_stale_sources": [RAW1, RAW2]},  # RAW1 is current now: an extra recorded one
        ),
        encoding="utf-8",
    )
    response = files_client.get(WIKI.format(library_id=library_id) + "/backlog")
    assert response.status_code == 200
    backlog = response.json()
    assert sorted(entry["slug"] for entry in backlog["stale"]) == ["stale-extra", "stale-old"]
    assert [entry["slug"] for entry in backlog["flagged"]] == ["flagged"]
    assert [item["path"] for item in backlog["uncovered"]] == [RAW3]


def client_library(client):
    return client.app.state.libraries.get(client.app.state.hub.libraries("active")[0][0]["id"])


# ---- the list of articles --------------------------------------------------------------------


def test_the_list_of_articles_says_every_field(files_client):
    library_id = seeded_id(files_client)
    response = files_client.get(WIKI.format(library_id=library_id))
    assert response.status_code == 200
    listing = response.json()
    assert [item["slug"] for item in listing["items"]] == [
        "attendance",
        "flagged",
        "stale-marked",
        "stale-old",
    ]
    attendance = listing["items"][0]
    assert attendance["title"] == "考勤制度"
    assert attendance["category"] == "references"
    assert attendance["path"] == "wiki/references/attendance.md"
    assert attendance["summary"] == "考勤制度的摘要。"
    assert attendance["tags"] == ["hr"]
    assert attendance["sources"] == [RAW1]
    assert attendance["updated"] == "2026-12-20"
    assert attendance["needs_recompile"] is False
    assert listing["items"][1]["needs_recompile"] is True
    assert sorted(listing["warnings"]) == ["wiki/concepts/broken.md", "wiki/concepts/no-cite.md"]


# ---- one article -----------------------------------------------------------------------------


def test_one_article_is_answered_with_everything_read_out_of_it(files_client):
    library_id = seeded_id(files_client)
    library = client_library(files_client)
    url = WIKI.format(library_id=library_id) + "/attendance.md"
    response = files_client.get(url)
    assert response.status_code == 200
    said = response.json()
    assert said["path"] == "wiki/references/attendance.md"
    assert said["slug"] == "attendance"
    assert said["category"] == "references"
    assert said["text"] == (library.path / "wiki/references/attendance.md").read_text(encoding="utf-8")
    assert said["frontmatter"]["title"] == "考勤制度"
    assert said["body_start_line"] == said["text"].splitlines().index("# 考勤制度") + 1
    assert said["checks"] == [
        {
            "key": "k1",
            "path": RAW1,
            "start_line": 3,
            "end_line": 3,
            "quote": HOURS,
            "ok": True,
            "code": None,
            "detail": None,
            "file_line_start": 8,
            "file_line_end": 8,
            "page": None,
        }
    ]
    assert said["markers"] == [{"line": 12, "key": "k1"}]
    assert said["lore_relations"] == []
    assert said["needs_recompile"] is False


def test_a_marker_line_is_the_line_of_the_file_of_the_article(files_client):
    """The check above fixes the numbers for one file; here the marker moves with the body."""
    library_id = seeded_id(files_client)
    library = client_library(files_client)
    path = library.path / "wiki/topics/flagged.md"
    body = path.read_text(encoding="utf-8")
    path.write_text(body.replace("# 待重写", "# 待重写\n\n一段引言。"), encoding="utf-8")
    library.sync()
    said = files_client.get(WIKI.format(library_id=library_id) + "/flagged.md").json()
    assert said["markers"] == [{"line": 15, "key": "k1"}]
    assert said["needs_recompile"] is True


def test_an_article_that_is_not_there_is_404(files_client):
    library_id = seeded_id(files_client)
    response = files_client.get(WIKI.format(library_id=library_id) + "/nowhere.md")
    assert response.status_code == 404
    assert response.json()["type"].endswith("wiki-not-found")


# ---- the reads change nothing ----------------------------------------------------------------


def test_the_reads_leave_the_library_as_it_is(files_client):
    library_id = seeded_id(files_client)
    library = client_library(files_client)
    assert git("status", "--porcelain", cwd=library.path) == ""
    for path in ("/backlog", "", "/attendance.md", "/stale-old.md"):
        response = files_client.get(WIKI.format(library_id=library_id) + path)
        assert response.status_code == 200, response.text
    assert git("status", "--porcelain", cwd=library.path) == ""
    assert library.revision() == 2  # the making, then the commit of the seed


# ---- the contract ----------------------------------------------------------------------------


def test_the_routes_are_the_ones_the_contract_declares(files_client):
    from lore_library import contracts

    served = files_client.get("/openapi.json")
    assert served.status_code == 200
    assert contracts.registered(files_client.app) == contracts.declared(served.json())
    document = served.json()
    jsonschema.validate(
        document["paths"]["/v1/libraries/{library_id}/wiki/backlog"]["get"]["responses"]["200"]["content"][
            "application/json"
        ]["example"],
        _schema_of(document, "/v1/libraries/{library_id}/wiki/backlog"),
    )


def _schema_of(document, path):
    schema = document["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]

    def deref(node):
        if isinstance(node, dict):
            if set(node) == {"$ref"}:
                target = document
                for segment in node["$ref"][2:].split("/"):
                    target = target[segment]
                return deref(target)
            return {key: deref(value) for key, value in node.items()}
        if isinstance(node, list):
            return [deref(item) for item in node]
        return node

    return deref(schema)


# Planning with fixed readings, before the compile and publication steps.
@pytest.fixture
def planning(files_client):
    library = seeded(files_client)
    body = ("考勤八小时", "加班两小时", "仅留索引", "未摘取的正文")
    (library.path / RAW3).write_text(raw_file("考勤制度", "2026-12-21", body), encoding="utf-8")
    uncovered, _, _, readable, records, _ = files_compile._survey(library, "incremental", [])
    replies = iter(
        [
            [{"kind": "claim", "line": 3, "quote": HOURS}],
            [{"kind": "topic", "line": 1, "quote": body[0]}, {"kind": "claim", "line": 2, "quote": body[1]}],
        ]
    )
    readings = {
        path: read_source(library, records[path], lambda *_: json.dumps(next(replies)), 500, admission=None)
        for path in (RAW1, RAW3)
    }
    sizes = {path: len(files_compile._shown_text(library, path)[0]) for path in readings}
    return dict(
        library=library,
        readings=readings,
        uncovered=uncovered,
        forced=set(),
        readable=readable,
        records=records,
        shown_chars=sizes,
        limit=100,
    )


def _range_plan():
    return {
        "articles": [
            dict(
                slug="attendance",
                action="update",
                category="reference",
                title="考勤",
                sources=[RAW1, RAW3],
                ranges={RAW1: [[3, 3]], RAW3: [[1, 1], [1, 1]]},
                reason="合并两份考勤规定",
            ),
            dict(
                slug="overtime",
                action="create",
                category="topic",
                title="加班",
                sources=[RAW3],
                ranges={RAW3: [[2, 2]]},
                reason="独立说明加班时长",
            ),
        ],
        "drop": [],
        "not_covered": [dict(path=RAW3, start_line=3, end_line=4, reason="明细仅留索引")],
    }


def test_planning_uses_clues_and_both_library_guides(planning):
    prompts = [
        files_compile.plan_prompt(f"Scope: {scope}", f"Compile Guidance: {guide}", **planning)
        for scope, guide in [("考勤", "合写"), ("加班", "单列")]
    ]
    assert prompts[0] != prompts[1]
    assert "Scope: 考勤" in prompts[0] and "Compile Guidance: 合写" in prompts[0]
    assert "Scope: 加班" in prompts[1] and "Compile Guidance: 单列" in prompts[1]
    for prompt in prompts:
        assert "attendance" in prompt and HOURS in prompt
        assert "L1 topic" in prompt and "考勤八小时" in prompt and "加班两小时" in prompt
        assert "未摘取的正文" not in prompt and RAW2 not in prompt
        assert "ranges" in prompt and "not_covered" in prompt


def test_planning_merges_two_sources_and_reuses_one_at_exact_display_budget(planning):
    plan = _range_plan()
    limit = len(f"L3|{HOURS}\nL1|考勤八小时\n")
    assert files_compile._check_plan(plan, **dict(planning, limit=limit)) == []
    errors = files_compile._check_plan(plan, **dict(planning, limit=limit - 1))
    assert errors == [
        dict(path="articles[0].sources", code="input-too-large", detail=f"attendance: {limit} characters")
    ]
    detail = files_compile._plan_fault_lines(
        errors, plan, planning["records"], planning["shown_chars"], limit - 1
    )
    assert "缩小取材范围" in detail and "拆成" not in detail
    assert plan["not_covered"][0]["start_line"] == 3
    assert len({item["slug"] for item in plan["articles"]}) == 2
    del plan["articles"][0]["ranges"]
    assert (
        files_compile._check_plan(plan, **dict(planning, limit=sum(planning["shown_chars"].values()))) == []
    )
    assert files_compile._check_plan(plan, **dict(planning, limit=limit))[0]["code"] == "input-too-large"


@pytest.mark.parametrize("ranges", [[], [[0, 1]], [[1, 5]], [[2, 1]], [[True, 1]], [[1]], [[1, "2"]]])
def test_planning_refuses_invalid_ranges(planning, ranges):
    plan = _range_plan()
    plan["articles"][1]["ranges"][RAW3] = ranges
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "invalid-range"


@pytest.mark.parametrize(
    "change",
    [
        {"library_id": "other"},
        {"version": -1},
        {"content_sha256": "changed"},
        {"ranges": ((1, 2), (4, 4))},
        {"gaps": (ReadingGap(3, 3, None, "invalid_reply"),)},
    ],
)
def test_incomplete_or_foreign_readings_cannot_enter_planning(planning, change):
    readings = planning["readings"]
    readings[RAW3] = replace(readings[RAW3], **change)
    with pytest.raises(ValueError, match="reading"):
        files_compile.plan_prompt("", "", **planning)
    assert files_compile._check_plan(_range_plan(), **planning)[0]["code"] == "invalid-reading"


def test_planning_refuses_omission_foreign_paths_and_unexplained_remainders(planning):
    plan = _range_plan()
    plan["articles"] = []
    plan["not_covered"] = []
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "uncovered-source-missing"
    plan["not_covered"] = [dict(path="raw/other.md", reason="暂缓")]
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "invalid-plan"
    plan = _range_plan()
    plan["not_covered"][0]["reason"] = " "
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "invalid-plan"
    plan["not_covered"][0].update(reason="暂缓", end_line=5)
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "invalid-range"
    plan = _range_plan()
    plan["articles"][1].update(sources=["raw/other.md"], ranges={"raw/other.md": [[1, 1]]})
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "source-not-found"


def test_partial_deferral_cannot_hide_an_omitted_clue(planning):
    plan = _range_plan()
    plan["articles"].pop()
    assert files_compile._check_plan(plan, **planning) == [
        dict(path="not_covered", code="unassigned-clue", detail=f"{RAW3}: L2")
    ]
    plan["not_covered"][0]["start_line"] = 2
    assert files_compile._check_plan(plan, **planning) == []


def test_deferring_only_the_identified_topics_needs_no_article(planning):
    plan = dict(articles=[], drop=[], not_covered=[dict(path=RAW3, start_line=1, end_line=2, reason="暂缓")])
    plan["not_covered"].append(dict(path=RAW1, reason="保留既有文章"))
    assert files_compile._check_plan(plan, **planning) == []
    plan["not_covered"][0]["end_line"] = 1
    assert files_compile._check_plan(plan, **planning)[0]["code"] == "unassigned-clue"


def test_deleted_source_invalidates_previous_reading(planning):
    library = planning["library"]
    (library.path / RAW3).unlink()
    library.sync()
    errors = files_compile._check_plan(_range_plan(), **planning)
    assert errors[0]["code"] == "invalid-reading" and RAW3 in errors[0]["detail"]
    with pytest.raises(ValueError, match=RAW3):
        files_compile.plan_prompt("", "", **planning)


def test_storage_failures_remain_visible(planning, monkeypatch):
    def fail(source_id):
        raise files_compile.LibraryError("invalid-source-file")

    monkeypatch.setattr(planning["library"], "record", fail)
    with pytest.raises(files_compile.LibraryError, match="invalid-source-file"):
        files_compile._check_plan(_range_plan(), **planning)


def test_omitted_existing_source_needs_a_disposition(planning):
    plan = _range_plan()
    article = plan["articles"][0]
    article["sources"].remove(RAW1)
    del article["ranges"][RAW1]
    assert files_compile._check_plan(plan, **planning) == [
        dict(path="not_covered", code="unassigned-clue", detail=f"{RAW1}: L3")
    ]
    plan["not_covered"].append(dict(path=RAW1, reason="已有文章保留"))
    assert files_compile._check_plan(plan, **planning) == []
    plan["not_covered"].pop()
    article["sources"].append(RAW1)
    del article["ranges"]
    assert files_compile._check_plan(plan, **planning) == []


def test_source_deleted_during_range_read_invalidates_plan(planning, monkeypatch):
    library = planning["library"]
    read = library.read_source

    def delete_before_read(path):
        if path == RAW3:
            (library.path / path).unlink()
            library.sync()
        return read(path)

    monkeypatch.setattr(library, "read_source", delete_before_read)
    assert files_compile._check_plan(_range_plan(), **planning) == [
        dict(path="articles[0].ranges", code="invalid-reading", detail=RAW3)
    ]


def test_range_read_preserves_other_storage_errors(planning, monkeypatch):
    def fail(path):
        raise files_compile.LibraryError("invalid-source-file")

    monkeypatch.setattr(planning["library"], "read_source", fail)
    with pytest.raises(files_compile.LibraryError, match="invalid-source-file"):
        files_compile._check_plan(_range_plan(), **planning)
