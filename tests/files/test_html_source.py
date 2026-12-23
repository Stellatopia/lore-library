"""HTML sources under the ``files`` storage: extraction, upload, position map, compile and ask.

The HTML files are synthetic, written here. Real Git in temporary directories, no database, no real
model: the compile and ask tests answer with scripted model replies.
"""

import hashlib
import json

import pytest
from library_tools import git
from test_files_search import SearchQmd, replay

from files.files_tools import files_client, service  # noqa: F401 - the fixture, imported for pytest
from lore_library.config import DEFAULT_UPLOAD_BYTES
from lore_library.files_api import check_upload
from lore_library.html_extract import HtmlRejected, extract_html
from lore_library.knowledge.llm import ModelResponse
from lore_library.problems import Problem
from lore_library.sources import MAX_BYTES

COLLECTION = "/v1/libraries"
SOURCES = COLLECTION + "/{library_id}/sources"
CONTENT = SOURCES + "/{source_id}/content"
RESOLVE = SOURCES + "/resolve"
CITATIONS = COLLECTION + "/{library_id}/citations/verify"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}

ARTICLE_LINES = [
    "<!doctype html>",
    "<html>",
    "<head>",
    "  <title>季度报告</title>",
    "  <style>body { color: red; }</style>",
    "  <script>alert('no')</script>",
    "</head>",
    "<body>",
    "  <h1>季度报告</h1>",
    "  <p>本季度收入增长 <strong>24%</strong>。</p>",
    "  <h2>明细</h2>",
    "  <table>",
    "    <thead>",
    "      <tr><th>项目</th><th>金额</th></tr>",
    "    </thead>",
    "    <tbody>",
    "      <tr><td>收入</td><td>120 万元</td></tr>",
    "      <tr><td>成本</td><td>80 万元</td></tr>",
    "    </tbody>",
    "  </table>",
    "  <ul>",
    "    <li>收入同比增长</li>",
    "    <li>成本保持稳定</li>",
    "  </ul>",
    "</body>",
    "</html>",
]
ARTICLE_HTML = "\n".join(ARTICLE_LINES) + "\n"
ARTICLE_BODY = "\n".join(
    [
        "# 季度报告",
        "",
        "本季度收入增长 24%。",
        "",
        "## 明细",
        "",
        "| 项目 | 金额 |",
        "| --- | --- |",
        "| 收入 | 120 万元 |",
        "| 成本 | 80 万元 |",
        "",
        "- 收入同比增长",
        "- 成本保持稳定",
    ]
)
ARTICLE_SOURCE_LINES = [9, None, 10, None, 11, None, 14, 14, 17, 18, None, 22, 23]

LIST_LINES = [
    "<!doctype html>",
    "<html>",
    "<body>",
    "<h1>目录</h1>",
    "<ol>",
    "  <li>第一条</li>",
    "  <li>第二条",
    "    <ul>",
    "      <li>子项</li>",
    "    </ul>",
    "  </li>",
    "</ol>",
    "</body>",
    "</html>",
]
LIST_HTML = "\n".join(LIST_LINES) + "\n"
LIST_BODY = "# 目录\n\n1. 第一条\n2. 第二条\n  - 子项"
LIST_SOURCE_LINES = [4, None, 6, 7, 9]

STOCK_LINES = [
    "<!doctype html>",
    "<html>",
    "<body>",
    "  <h1>库存报告</h1>",
    "  <p>zheron252q 当前库存是 37 罐。</p>",
    "  <p>备注：合成数据。</p>",
    "</body>",
    "</html>",
]
STOCK_HTML = "\n".join(STOCK_LINES) + "\n"
STOCK_QUOTE = "zheron252q 当前库存是 37 罐。"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def made(client, name="reports"):
    response = client.post(COLLECTION, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, library_id, filename, data, **parameters):
    return client.post(
        SOURCES.format(library_id=library_id),
        params={"filename": filename, **parameters},
        content=data,
        headers=OCTET_STREAM,
    )


def ingested(client, library_id, filename, data, **parameters):
    response = upload(client, library_id, filename, data, **parameters)
    assert response.status_code == 201, response.text
    return response.json()


def problem(response, status, kind):
    assert response.status_code == status, response.text
    assert response.json()["type"] == f"urn:lorelibrary:problem:{kind}"
    return response.json()


def where(client, library):
    return client.app.state.hub.path / library["path"]


def body_of(raw_path):
    return raw_path.read_bytes().split(b"\n---\n\n", 1)[1].decode("utf-8")


def lines_of(client, library, source, start, end):
    response = client.get(
        CONTENT.format(library_id=library["id"], source_id=source["id"]),
        params={"start_line": start, "end_line": end},
    )
    assert response.status_code == 200, response.text
    return response.json()


def positions_of(client, library, source):
    name = source["path"].rsplit("/", 1)[-1].removesuffix(".md")
    kind = source["path"].split("/")[1]
    return where(client, library) / "lore" / "sources" / kind / f"{name}.json"


# ---- extraction ---------------------------------------------------------------------------------


def test_extract_html_keeps_headings_lists_and_tables_and_their_source_lines():
    extracted = extract_html(ARTICLE_HTML.encode("utf-8"))
    assert extracted.text == ARTICLE_BODY
    assert list(extracted.source_lines) == ARTICLE_SOURCE_LINES
    assert "body { color: red; }" not in extracted.text
    assert "alert" not in extracted.text
    assert extracted.tool.startswith("html.parser (Python ")


def test_extract_html_numbers_and_indents_nested_list_items():
    extracted = extract_html(LIST_HTML.encode("utf-8"))
    assert extracted.text == LIST_BODY
    assert list(extracted.source_lines) == LIST_SOURCE_LINES


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"just some text, not html\n", "not-html"),
        (b"<html><body>   </body></html>\n", "empty"),
        (b"<html><body><script>alert(1)</script></body></html>\n", "empty"),
        (b"\xff\xfe not utf-8", "invalid-encoding"),
    ],
    ids=["not-html", "blank-page", "scripts-only", "not-utf8"],
)
def test_extract_html_refuses_files_it_cannot_read(data, reason):
    with pytest.raises(HtmlRejected) as rejected:
        extract_html(data)
    assert rejected.value.reason == reason and rejected.value.detail


# ---- upload -------------------------------------------------------------------------------------


def test_an_html_upload_writes_the_original_raw_file_and_position_map_in_one_commit(files_client):
    library = made(files_client)
    data = ARTICLE_HTML.encode("utf-8")
    source = ingested(files_client, library["id"], "quarterly.html", data)
    root = where(files_client, library)
    assert source["format"] == "html" and source["type"] == "articles"
    assert source["path"].startswith("raw/articles/")
    assert source["id"] == source["sha256"] == sha256(data)
    assert source["line_count"] == len(ARTICLE_SOURCE_LINES)
    extracted = extract_html(data)
    original = root / "lore/originals" / f"{sha256(data)}.html"
    assert original.read_bytes() == data
    raw = root / source["path"]
    assert body_of(raw) == extracted.text
    fields = raw.read_text(encoding="utf-8").split("\n---\n", 1)[0]
    assert 'content_format: "html"' in fields and 'extraction_status: "ok"' in fields
    assert 'extraction_tool: "html.parser' in fields
    positions = json.loads(positions_of(files_client, library, source).read_text(encoding="utf-8"))
    assert positions["body_sha256"] == sha256(extracted.text.encode("utf-8"))
    assert positions["source_lines"] == ARTICLE_SOURCE_LINES
    story = git("show", "--name-only", "--format=", "HEAD", cwd=root).splitlines()
    for path in (
        f"lore/originals/{sha256(data)}.html",
        source["path"],
        positions_of(files_client, library, source).relative_to(root).as_posix(),
    ):
        assert path in story
    assert git("status", "--porcelain", cwd=root) == ""


def test_the_lines_of_an_html_source_carry_their_original_source_line(files_client):
    library = made(files_client)
    data = ARTICLE_HTML.encode("utf-8")
    source = ingested(files_client, library["id"], "quarterly.html", data)
    said = lines_of(files_client, library, source, 1, len(ARTICLE_SOURCE_LINES))
    assert [line["text"] for line in said["lines"]] == ARTICLE_BODY.split("\n")
    assert [line.get("source_line") for line in said["lines"]] == ARTICLE_SOURCE_LINES
    assert all(line["page"] is None for line in said["lines"])
    reported = said["lines"][2]
    assert reported["source_line"] == 10 and reported["text"] == "本季度收入增长 24%。"
    answer = files_client.post(
        RESOLVE.format(library_id=library["id"]),
        json={
            "source_ref": {"source_id": source["id"], "start_line": 3, "end_line": 3},
            "quote": "本季度收入增长 24%。",
        },
    ).json()
    assert answer["status"] == "resolved"
    assert answer["lines"][0]["source_line"] == 10
    assert answer["citation"] == {"ok": True}
    checked = files_client.post(
        CITATIONS.format(library_id=library["id"]),
        json={"path": source["path"], "start_line": 3, "end_line": 3, "quote": "本季度收入增长 24%。"},
    ).json()
    assert checked["ok"] is True and checked["source_line"] == 10


def test_an_html_upload_keeps_the_source_original_bytes(files_client):
    library = made(files_client)
    data = LIST_HTML.encode("utf-8")
    source = ingested(files_client, library["id"], "contents.html", data)
    response = files_client.get(CONTENT.format(library_id=library["id"], source_id=source["id"]))
    assert response.status_code == 200, response.text
    assert response.content == data
    assert response.headers["content-type"].startswith("text/html")


def test_an_html_upload_carries_its_validity_into_the_front_matter(files_client):
    library = made(files_client)
    source = ingested(
        files_client,
        library["id"],
        "contents.html",
        LIST_HTML.encode("utf-8"),
        valid_until="2026-12-31",
        reason="目录页，年底换版",
    )
    assert source["valid_until"] == "2026-12-31" and source["reason"] == "目录页，年底换版"
    head = (where(files_client, library) / source["path"]).read_text(encoding="utf-8").split("\n---\n", 1)[0]
    assert 'lore_valid_until: "2026-12-31"' in head
    assert 'lore_reason: "目录页，年底换版"' in head


def test_bad_html_files_are_refused_with_a_clear_reason_and_write_nothing(files_client):
    library = made(files_client)
    not_html = problem(
        upload(files_client, library["id"], "bad.html", b"this is not HTML\n"), 415, "unsupported-media-type"
    )
    assert "not-html" in not_html["detail"]
    empty = problem(
        upload(files_client, library["id"], "empty.html", b"<html><body> </body></html>\n"),
        415,
        "unsupported-media-type",
    )
    assert "empty" in empty["detail"]
    problem(upload(files_client, library["id"], "blank.html", b"   \n"), 422, "invalid-input")
    problem(
        upload(files_client, library["id"], "paper.html", STOCK_HTML.encode("utf-8"), type="papers"),
        422,
        "invalid-input",
    )
    assert files_client.get(SOURCES.format(library_id=library["id"])).json()["items"] == []


def test_a_broken_html_position_map_or_original_is_reported(files_client):
    library = made(files_client)
    source = ingested(files_client, library["id"], "contents.html", LIST_HTML.encode("utf-8"))
    places = positions_of(files_client, library, source)
    saved = places.read_text(encoding="utf-8")
    places.write_bytes(b"not json\n")
    problem(
        files_client.get(
            CONTENT.format(library_id=library["id"], source_id=source["id"]),
            params={"start_line": 1, "end_line": 1},
        ),
        422,
        "invalid-source-file",
    )
    places.write_text(saved, encoding="utf-8")
    original = where(files_client, library) / "lore/originals" / f"{source['id']}.html"
    original.write_bytes(original.read_bytes()[:-1] + b"x")
    problem(
        files_client.get(
            CONTENT.format(library_id=library["id"], source_id=source["id"]),
            params={"start_line": 1, "end_line": 1},
        ),
        500,
        "source-integrity-failure",
    )


def test_removing_an_html_source_takes_its_original_and_position_map(tmp_path, monkeypatch):
    with service(monkeypatch, tmp_path) as client:
        library = made(client)
        source = ingested(client, library["id"], "quarterly.html", ARTICLE_HTML.encode("utf-8"))
        root = where(client, library)
        raw = root / source["path"]
        original = root / "lore/originals" / f"{source['id']}.html"
        positions = positions_of(client, library, source)
        assert raw.exists() and original.exists() and positions.exists()
        response = client.post(
            f"/v1/libraries/{library['id']}/sources/{source['id']}/remove",
            json={"reason": "清理"},
        )
        assert response.status_code == 200, response.text
        assert not raw.exists() and not original.exists() and not positions.exists()
        assert git("status", "--porcelain", cwd=root) == ""


def test_check_upload_applies_the_shared_text_limit_to_html():
    with pytest.raises(Problem) as over:
        check_upload("big.html", None, b"<p>" + b"x" * MAX_BYTES, DEFAULT_UPLOAD_BYTES)
    assert over.value.kind == "source-too-large"
    check_upload("small.html", None, b"<p>x</p>", DEFAULT_UPLOAD_BYTES)
    with pytest.raises(Problem) as over_pdf_setting:
        check_upload("big.html", None, b"<p>" + b"x" * MAX_BYTES, 100_000_000)
    assert over_pdf_setting.value.kind == "source-too-large"  # HTML keeps the text limit


# ---- compile and ask ----------------------------------------------------------------------------


class CompileModel:
    def __init__(self, replies):
        self.replies = dict(replies)
        self.labels = []

    def complete(self, request):
        self.labels.append(request.label)
        return ModelResponse(
            text=self.replies[request.label],
            usage={"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 0, "cached_tokens": None},
            record={"label": request.label, "outcome": "ok"},
        )


class AskModel:
    def __init__(self):
        self.replies = []

    def complete(self, request):
        return ModelResponse(
            text=self.replies.pop(0),
            usage={"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 0, "cached_tokens": None},
            record={"label": request.label, "outcome": "ok"},
        )


def test_compile_cites_an_html_source_and_reports_its_original_line(tmp_path, monkeypatch):
    model = CompileModel({})
    with service(monkeypatch, tmp_path, model=model) as client:
        library = made(client, "stock")
        source = ingested(client, library["id"], "stock.html", STOCK_HTML.encode("utf-8"))
        path = source["path"]
        slug = "stock-report"
        model.replies = {
            "plan": json.dumps(
                {
                    "articles": [
                        {
                            "slug": slug,
                            "action": "create",
                            "title": "库存报告",
                            "category": "reference",
                            "sources": [path],
                            "reason": "新入库的 HTML 来源",
                        }
                    ],
                    "drop": [],
                    "not_covered": [],
                },
                ensure_ascii=False,
            ),
            f"write:{slug}": json.dumps(
                {
                    "title": "库存报告",
                    "summary": "合成库存数据。",
                    "body": f"{STOCK_QUOTE}[^k1]\n",
                    "citations": [
                        {
                            "key": "k1",
                            "path": path,
                            "start_line": 3,
                            "end_line": 3,
                            "quote": STOCK_QUOTE,
                        }
                    ],
                    "tags": ["stock"],
                    "aliases": [],
                    "confidence": "high",
                    "volatility": "cold",
                    "see_also": [],
                    "source_notes": [],
                    "relations": [],
                },
                ensure_ascii=False,
            ),
        }
        report = client.post(f"/v1/libraries/{library['id']}/wiki/generate", json={}).json()
        assert report["status"] == "completed", report
        assert report["published"] is True
        article = client.get(f"/v1/libraries/{library['id']}/wiki/{slug}.md").json()
        assert article["checks"][0]["ok"] is True
        assert article["checks"][0]["start_line"] == 3
        assert article["checks"][0]["source_line"] == 5  # the paragraph's line in stock.html


def test_ask_cites_an_html_source_and_reports_its_original_line(tmp_path, monkeypatch):
    fake = SearchQmd()
    model = AskModel()
    with service(monkeypatch, tmp_path, qmd=fake, model=model) as client:
        library = made(client, "stock")
        source = ingested(client, library["id"], "stock.html", STOCK_HTML.encode("utf-8"))
        held = client.app.state.libraries.get(library["id"])
        wiki_id = str(held.config().get("wiki_id"))
        raw_collection = f"raw-{wiki_id}"
        source_view = held.read_source(source["path"])
        match_line = source_view.line_offset + 5
        fake.results[(raw_collection, "zheron252q")] = [
            replay(
                raw_collection,
                source["path"].split("/", 1)[1],
                match_line,
                3,
                3,
                body=STOCK_QUOTE,
            )
        ]
        model.replies = [
            json.dumps(
                {"status": "answered", "answer": f"{STOCK_QUOTE}[E1]", "missing": None}, ensure_ascii=False
            )
        ]
        response = client.post(
            f"/v1/libraries/{library['id']}/ask", json={"question": "zheron252q 库存是多少？"}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["grounding_status"] == "grounded"
        reference = body["references"][0]
        assert reference["path"] == source["path"]
        assert reference["start_line"] == 3
        assert reference["source_line"] == 5
        assert STOCK_QUOTE in reference["text"]
