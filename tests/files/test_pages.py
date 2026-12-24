"""The read-only pages of the ``files`` storage (LL-L10a-1): libraries, one library and its tree,
an article with its citation table, a source with its numbered lines and the errors as pages.

Every test starts a service on a temporary library root and runtime directory, creates a library
through the JSON interface and writes its files by hand, committed with ``sync``. No database, no
model and no browser.
"""

import asyncio
import html as html_lib
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from library_tools import git

from files.files_tools import library_root, no_database, runtime_dir
from lore_library import frontmatter
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.page import routes

COLLECTION = "/v1/libraries"
RAW1 = "raw/articles/2026-12-20-attendance.md"
RAW2 = "raw/articles/2026-12-19-old.md"
RAW3 = "raw/articles/2026-12-18-older.md"
RAW4 = "raw/papers/2026-12-21-report.md"
ARTICLE = "wiki/references/annual-leave.md"
SICK = "wiki/topics/sick-leave.md"
FLAGGED = "wiki/topics/flagged.md"
NOBODY = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
HOURS = "全职员工每个工作日工作八小时。"
LEAVE = "全职员工每年享有十天年假。"


def write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def raw_file(title, ingested, body, more=None):
    fields = {"title": title, "ingested": ingested, **(more or {})}
    return f"---\n{frontmatter.dump(fields)}\n---\n\n" + "\n".join(body) + "\n"


def definition(key, quote, title, source, line):
    return f'[^{key}]: "{quote}" — [{title}](../../{source}#L{line})'


def article_file(title, category, sources, body, definitions, more=None):
    fields = {
        "title": title,
        "category": category,
        "sources": sources,
        "updated": "2026-12-20",
        "confidence": "high",
        "tags": ["hr", "leave"],
        **(more or {}),
    }
    return (
        f"---\n{frontmatter.dump(fields)}\n---\n\n" + "\n".join(body) + "\n\n" + "\n".join(definitions) + "\n"
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A service whose default host is loopback, so the page routes answer."""
    no_database(monkeypatch)
    library_root(tmp_path).mkdir()
    app = create_app(
        storage=FILES,
        library_root=library_root(tmp_path),
        runtime_dir=runtime_dir(tmp_path),
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def seeded(client):
    response = client.post(
        COLLECTION,
        json={"name": "handbook", "title": "员工手册", "description": "<b>说明</b>"},
    )
    assert response.status_code == 201, response.text
    record = response.json()
    library_id = record["id"]
    library = client.app.state.libraries.get(library_id)
    root = library.path
    write(
        root,
        RAW1,
        raw_file("考勤制度", "2026-12-20", ["# 考勤制度", "", LEAVE, HOURS]),
    )
    write(
        root,
        RAW2,
        raw_file("旧考勤", "2026-12-19", ["# 旧考勤", "", "旧的规定。"], {"lore_status": "expired"}),
    )
    write(
        root,
        RAW3,
        raw_file(
            "更旧的考勤", "2026-12-18", ["# 更旧的考勤", "", "更旧的规定。"], {"lore_status": "superseded"}
        ),
    )
    write(
        root,
        RAW4,
        raw_file(
            "年度报告",
            "2026-12-21",
            ["## Page 1", "第一页的数据。", "## Page 2", "第二页的数据。"],
            {"lore_format": "pdf"},
        ),
    )
    write(
        root,
        ARTICLE,
        article_file(
            "年假规定",
            "reference",
            [RAW1],
            [
                "# 年假规定",
                "",
                f"{LEAVE}[^k1] 另一条引用没有通过。[^k2]",
                "",
                "<script>alert(1)</script>",
                "",
                '<img src=x onerror="alert(1)">',
                "",
                "[[sick-leave|病假规定]] 和 [病假规定](../topics/sick-leave.md)",
            ],
            [
                definition("k1", LEAVE, "考勤制度", RAW1, 3),
                definition("k2", "这句话不在原文那几行里，核对不过", "考勤制度", RAW1, 3),
                "",
            ],
        ),
    )
    write(
        root,
        SICK,
        article_file(
            "病假规定",
            "topic",
            [RAW1],
            ["# 病假规定", "", f"{HOURS}[^k1]"],
            [definition("k1", HOURS, "考勤制度", RAW1, 4)],
        ),
    )
    write(
        root,
        FLAGGED,
        article_file(
            "待重写的文章",
            "topic",
            [RAW1],
            ["# 待重写", "", f"{LEAVE}[^k1]"],
            [definition("k1", LEAVE, "考勤制度", RAW1, 3)],
            {"lore_needs_recompile": "true"},
        ),
    )
    write(root, "lore/relations.jsonl", "{}\n")
    library.sync()
    return client, library_id, library, record


def view_url(library_id, path, **parameters):
    query = {"path": path}
    query.update({name: value for name, value in parameters.items() if value is not None})
    return f"/page/libraries/{library_id}/view?{urlencode(query)}"


def get_view(client, library_id, path, **parameters):
    return client.get(view_url(library_id, path, **parameters))


def hrefs(document):
    return [html_lib.unescape(href) for href in re.findall(r'href="([^"]*)"', document)]


def query_of(href):
    return {key: values[0] for key, values in parse_qs(urlsplit(href).query).items()}


def tree_paths(document, library_id):
    prefix = f"/page/libraries/{library_id}/view?"
    return {
        query_of(href)["path"]
        for href in hrefs(document)
        if href.startswith(prefix) and "path" in query_of(href)
    }


def test_the_list_opens_without_libraries_and_lists_a_created_one(client):
    empty = client.get("/page/libraries")
    assert empty.status_code == 200, empty.text
    assert "还没有库" in empty.text

    made = client.post(COLLECTION, json={"name": "handbook", "title": "员工手册"})
    assert made.status_code == 201, made.text

    listed = client.get("/page/libraries")
    assert listed.status_code == 200, listed.text
    assert "员工手册" in listed.text and "handbook" in listed.text
    assert f"/page/libraries/{made.json()['id']}" in listed.text


def test_the_root_redirects_to_the_list(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/page/libraries"


def test_the_tree_lists_the_tracked_files_and_marks_stale_ones(seeded):
    client, library_id, library, _ = seeded
    response = client.get(f"/page/libraries/{library_id}")
    assert response.status_code == 200, response.text
    expected = {
        path
        for path in git("ls-files", cwd=library.path).splitlines()
        if path and not path.startswith(".lore/")
    }
    assert tree_paths(response.text, library_id) == expected

    def badges(path):
        name = re.escape(path.rsplit("/", 1)[-1])
        match = re.search(rf"{name}</a>(.*?)</div>", response.text, re.S)
        assert match, path
        return match[1]

    assert "过期" in badges(RAW2)
    assert "被取代" in badges(RAW3)
    assert "待重写" in badges(FLAGGED)
    assert "过期" not in badges(RAW1)
    assert "来源：4 篇" in response.text
    assert "文章：3 篇" in response.text
    assert "待重写的文章：1 篇" in response.text
    assert "上次编译：还没有编译过" in response.text


def test_the_article_markers_links_and_citation_table(seeded):
    client, library_id, library, _ = seeded
    response = get_view(client, library_id, ARTICLE)
    assert response.status_code == 200, response.text
    page = response.text

    raw_text = (library.path / RAW1).read_text(encoding="utf-8")
    _, body = frontmatter.split(raw_text)
    offset = raw_text.count("\n", 0, len(raw_text) - len(body))
    editor_line = 3 + offset

    links = [href for href in hrefs(page) if query_of(href).get("path") == RAW1]
    assert links, "the citation marker did not become a link"
    marker = next(href for href in links if href.endswith(f"#L{editor_line}"))
    assert query_of(marker)["start"] == "3"
    assert query_of(marker)["end"] == "3"
    assert query_of(marker)["back"] == view_url(library_id, ARTICLE)
    assert f'title="{LEAVE}"' in page

    assert '<tr class="citation-row ok">' in page
    assert '<tr class="citation-row failed">' in page
    assert "已核对" in page and "未通过" in page
    assert "quote_not_found" in page

    assert '<a class="wikilink"' in page
    assert "[[sick-leave|" not in page
    assert view_url(library_id, SICK) in page
    assert ">病假规定</a>" in page
    assert any(query_of(href).get("path") == SICK for href in hrefs(page))
    assert not any("../topics" in href for href in hrefs(page))
    assert "年假规定" in page and "reference" in page and "2026-12-20" in page
    assert "high" in page and "hr" in page


def test_html_in_an_article_is_text(seeded):
    client, library_id, _, _ = seeded
    page = get_view(client, library_id, ARTICLE).text
    assert "<script" not in page
    assert "<img" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in page


def test_a_flagged_article_shows_the_rewrite_mark(seeded):
    client, library_id, _, _ = seeded
    page = get_view(client, library_id, FLAGGED).text
    assert "rewrite-flag" in page and "待重写" in page


def test_the_source_page_numbers_lines_and_highlights_the_range(seeded):
    client, library_id, library, _ = seeded
    response = get_view(
        client,
        library_id,
        RAW1,
        start=3,
        end=4,
        back=view_url(library_id, ARTICLE),
    )
    assert response.status_code == 200, response.text
    page = response.text

    raw_text = (library.path / RAW1).read_text(encoding="utf-8")
    _, body = frontmatter.split(raw_text)
    offset = raw_text.count("\n", 0, len(raw_text) - len(body))
    assert f'id="L{1 + offset}"' in page
    assert f'<span class="line-no">{1 + offset}</span>' in page
    assert f'class="source-line highlight" id="L{3 + offset}"' in page
    assert f'class="source-line highlight" id="L{4 + offset}"' in page
    assert f'class="source-line" id="L{2 + offset}"' in page
    assert '<details class="frontmatter">' in page
    assert "<summary>文件头</summary>" in page
    assert "返回" in page
    assert view_url(library_id, ARTICLE) in hrefs(page)


def test_a_pdf_source_shows_page_separators(seeded):
    client, library_id, _, _ = seeded
    page = get_view(client, library_id, RAW4).text
    assert "第 1 页" in page and "第 2 页" in page
    assert "source-page" in page
    assert "## Page 1" not in page


def test_non_markdown_files_are_not_shown(seeded):
    client, library_id, _, _ = seeded
    page = get_view(client, library_id, "lore/relations.jsonl").text
    assert "这个文件页面不显示，请到库里打开。" in page


def test_config_log_and_index_open(seeded):
    client, library_id, _, _ = seeded
    for path in ("config.md", "log.md", "_index.md"):
        response = get_view(client, library_id, path)
        assert response.status_code == 200, (path, response.text)
        assert "状态码：" not in response.text


def test_the_pages_answer_errors_as_pages(client, seeded):
    client, library_id, _, _ = seeded

    missing = client.get(f"/page/libraries/{NOBODY}")
    assert missing.status_code == 404
    assert "状态码：404" in missing.text and "library-not-found" in missing.text

    invalid = client.get(f"/page/libraries/{library_id}/view")
    assert invalid.status_code == 422
    assert "状态码：422" in invalid.text and "invalid-input" in invalid.text

    revision = client.get(f"{COLLECTION}/{library_id}").json()["revision"]
    archived = client.post(f"{COLLECTION}/{library_id}/archive", headers={"If-Match": f'"{revision}"'})
    assert archived.status_code == 200, archived.text
    conflict = client.get(f"/page/libraries/{library_id}")
    assert conflict.status_code == 409
    assert "状态码：409" in conflict.text and "library-archived" in conflict.text

    other = client.post(COLLECTION, json={"name": "second"}).json()["id"]
    client.app.state.libraries.forget(other)
    (client.app.state.hub.path / "wikis.json").write_text("{not json", encoding="utf-8")
    unavailable = client.get(f"/page/libraries/{other}")
    assert unavailable.status_code == 503
    assert "状态码：503" in unavailable.text and "storage-failure" in unavailable.text


def test_only_a_loopback_host_is_answered(client):
    assert client.get("/page/libraries", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/page/libraries", headers={"Host": "localhost:8000"}).status_code == 200
    assert client.get("/page/libraries", headers={"Host": "[::1]:8000"}).status_code == 200
    assert client.get("/page/libraries", headers={"Host": "127.0.0.1:8000"}).status_code == 200
    assert client.get("/v1/libraries", headers={"Host": "evil.example"}).status_code == 200


def test_security_headers_and_no_inline_script_or_style(seeded):
    client, library_id, _, _ = seeded
    paths = [
        "/page/libraries",
        f"/page/libraries/{library_id}",
        view_url(library_id, ARTICLE),
        view_url(library_id, RAW1),
        f"/page/libraries/{NOBODY}",
    ]
    for path in paths:
        response = client.get(path)
        assert response.headers["content-security-policy"] == "default-src 'self'", path
        assert not re.search(r"<script\b", response.text, re.I), path
        assert "style=" not in response.text, path
    assert client.get("/page/static/page.css").status_code == 200
    assert client.get("/page/static/app.js").status_code == 200


def test_the_openapi_document_has_no_page_addresses(client):
    document = client.get("/openapi.json").json()
    assert not [path for path in document["paths"] if path == "/" or path.startswith("/page")]


def test_the_list_escapes_the_description(client):
    made = client.post(
        COLLECTION,
        json={"name": "handbook", "title": "员工手册", "description": "<img src=x onerror=alert(1)>"},
    )
    assert made.status_code == 201, made.text
    page = client.get("/page/libraries").text
    assert "<img" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_uncommitted_changes_are_counted_and_not_shown(seeded):
    client, library_id, library, _ = seeded
    with (library.path / RAW1).open("a", encoding="utf-8") as handle:
        handle.write("未提交的行\n")
    library_page = client.get(f"/page/libraries/{library_id}").text
    assert "库里有 1 个没提交的改动" in library_page
    source_page = get_view(client, library_id, RAW1).text
    assert "未提交的行" not in source_page


def test_two_page_reads_do_not_block_each_other(seeded, monkeypatch):
    client, library_id, _, _ = seeded
    delay = 0.8
    original_init = routes.Snapshot.__init__

    def slow_snapshot(self, library):
        time.sleep(delay)
        original_init(self, library)

    monkeypatch.setattr(routes.Snapshot, "__init__", slow_snapshot)
    paths = ["/page/libraries", f"/page/libraries/{library_id}"]

    async def fetch_pairs():
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as async_client:

            async def fetch(path):
                started = time.monotonic()
                response = await async_client.get(path)
                return response, started, time.monotonic()

            return await asyncio.gather(*(fetch(path) for path in paths for _ in range(2)))

    results = asyncio.run(fetch_pairs())
    for index, path in enumerate(paths):
        pair = results[index * 2 : index * 2 + 2]
        for response, _, _ in pair:
            assert response.status_code == 200, (path, response.text)
            assert "员工手册" in response.text
        durations = [end - started for _, started, end in pair]
        elapsed = max(end for _, _, end in pair) - min(started for _, started, _ in pair)
        # Two reads at once take one delay, not the sum of both: they must overlap.
        assert elapsed < sum(durations) - delay * 0.5, (path, elapsed, durations)
