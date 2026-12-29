"""Reading the Wiki and the backlog under the ``files`` storage (LL-L4b-1): ``GET .../wiki``,
``GET .../wiki/{filename}`` and ``GET .../wiki/backlog``.

The library of a test is written by hand, raw files and articles with footnotes as the citation
design lays them out; nothing is compiled. Real Git in a temporary directory, no database, no
model.
"""

import jsonschema
from library_tools import git

from files.files_tools import files_client  # noqa: F401 - the fixture, imported for pytest
from lore_library import frontmatter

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
