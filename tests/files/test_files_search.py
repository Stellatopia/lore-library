"""Search over the ``files`` storage (LL-L6a-2 #144): the three steps of a query, the citations of
a hit followed to the lines of the original, and the search of ``raw/`` when the Wiki cannot give
a verified reference.

No real QMD runs here: one callable answers per command and replays the format of QMD's JSON.
The real QMD is checked by ``test_files_search_qmd.py``.
"""

import hashlib
import json
from unittest.mock import MagicMock

import jsonschema
import pytest

from files.files_tools import service
from lore_library import files_search, frontmatter
from lore_library.files_search import split_query

SEARCH = "/v1/libraries/{library_id}/search"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}
LEAVE = "全职员工每年享有十天年假，按入职日期折算。\n请假要提前一天申请。\n"
OVERTIME = "加班需要部门负责人批准。\n"


class SearchQmd:
    """QMD of the test: registered collections, updates, and results by (collection, query)."""

    def __init__(self):
        self.registered = {}
        self.calls = []
        self.results = {}
        self.fail_search = False
        self.fail_update = False
        self.available = True

    def __call__(self, *args):
        self.calls.append(args)
        if not self.available:
            return 1, "qmd is not running"
        if args[:2] == ("collection", "show"):
            if args[2] in self.registered:
                return 0, f"collection {args[2]}\n  Path: {self.registered[args[2]]}\n"
            return 1, "no such collection"
        if args[:2] == ("collection", "add"):
            self.registered[args[4]] = args[2]
            return 0, ""
        if args[:2] == ("collection", "remove"):
            self.registered.pop(args[2], None)
            return 0, ""
        if args[0] == "update":
            if self.fail_update:
                return 1, "the update failed"
            return 0, ""
        if args[0] == "search":
            if self.fail_search:
                return 1, "search failed"
            assert args[7] == "--"
            query = args[8]
            collection = args[2]
            top_k = int(args[4])
            self.searches = getattr(self, "searches", []) + [(collection, query, top_k)]
            value = self.results.get((collection, query), [])
            value = value() if callable(value) else value
            return 0, json.dumps(value[:top_k])
        return 0, ""

    def only(self, verb):
        return [call for call in self.calls if call[0] == verb]


def replay(collection, filename, line, start, count, *, body="正文", score=0, title="qmd title"):
    return {
        "file": f"qmd://{collection}/{filename}",
        "line": line,
        "score": score,
        "title": title,
        "snippet": f"@@ -{start},{count} @@ (0 before, 0 after)\n{body}",
    }


def upload(client, library_id, filename, body):
    answer = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": filename},
        content=body.encode("utf-8"),
        headers=OCTET_STREAM,
    )
    assert answer.status_code == 201, answer.text
    return answer.json()["path"]


@pytest.fixture
def searched(tmp_path, monkeypatch):
    """A service with a library, two uploaded sources and its QMD of the test."""
    fake = SearchQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        made = client.post("/v1/libraries", json={"name": "attendance", "title": "考勤和休假"})
        assert made.status_code == 201, made.text
        library_id = made.json()["id"]
        paths = [
            upload(client, library_id, "leave.md", LEAVE),
            upload(client, library_id, "overtime.md", OVERTIME),
        ]
        library = client.app.state.libraries.get(library_id)
        yield client, library_id, library, fake, paths


def write_article(library, path, text):
    library.apply({path: text.encode("utf-8")}, "compile", f"write {path}")


def standard_article(paths, *, title="年假规定"):
    return (
        "---\n"
        f'title: "{title}"\n'
        'category: "reference"\n'
        f'sources: ["{paths[0]}", "{paths[1]}"]\n'
        'updated: "2026-12-20"\n'
        "---\n"
        "\n"
        "# 年假规定\n"
        "\n"
        "全职员工每年享有十天年假，按入职日期折算。[^k1]\n"
        "\n"
        "加班需要部门负责人批准。[^k2]\n"
        "\n"
        f'[^k1]: "全职员工每年享有十天年假，按入职日期折算。" — [年假](<{paths[0]}#L1>)\n'
        f'[^k2]: "加班需要部门负责人批准。" — [加班](<{paths[1]}#L1>)\n'
    )


def search(client, library_id, query="年假", **extra):
    response = client.post(SEARCH.format(library_id=library_id), json={"query": query, **extra})
    assert response.status_code == 200, response.text
    body = response.json()
    served = client.get("/openapi.json").json()["components"]
    jsonschema.validate(body, {"$ref": "#/components/schemas/SearchResponse", "components": served})
    return body


def offset_of(library, path):
    text = (library.path / path).read_text(encoding="utf-8")
    _, body = frontmatter.split(text)
    return text.count("\n", 0, len(text) - len(body))


# -- the main path -----------------------------------------------------------------------------


def test_a_wiki_hit_follows_its_citations_to_the_lines_of_the_original(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    wiki_id = str(library.config().get("wiki_id"))
    collection = f"lib-{wiki_id}"
    fake.results[(collection, "年假")] = [
        replay(collection, "references/annual-leave.md", 10, 10, 3, body="全职员工每年享有十天年假")
    ]

    body = search(client, library_id, "年假")

    assert body["query"] == "年假"
    assert body["queries"] == ["年假"]
    assert body["engine"] == "qmd" and body["mode"] == "bm25"
    assert body["fallback"] is False
    assert len(body["hits"]) == 1
    hit = body["hits"][0]
    assert hit["hit_id"] == "qmd:1" and hit["original_rank"] == 1
    assert hit["layer"] == "wiki"
    assert hit["library_id"] == wiki_id
    assert hit["library_name"] == "attendance" and hit["library_title"] == "考勤和休假"
    assert hit["title"] == "年假规定"  # the front matter, not the title QMD gave
    assert hit["category"] == "reference" and hit["updated"] == "2026-12-20"
    assert hit["needs_recompile"] is False
    assert hit["snippet"] == "全职员工每年享有十天年假"
    assert hit["document"] == {
        "filename": "wiki/references/annual-leave.md",
        "start_line": 10,
        "end_line": 12,
        "match_line": 10,
    }
    assert hit["mapping_status"] == "mapped"
    assert hit["source_count"] == 2
    assert [ref["path"] for ref in hit["source_refs"]] == paths
    first = hit["source_refs"][0]
    assert first["text"] == "全职员工每年享有十天年假，按入职日期折算。"
    assert first["start_line"] == 1 and first["end_line"] == 1
    assert first["file_line_start"] - first["start_line"] == offset_of(library, paths[0])
    assert first["page"] is None
    assert first["title"] == "leave" and first["type"] == "articles" and first["status"] == "current"
    assert first["cited_by"] == [{"path": "wiki/references/annual-leave.md", "key": "k1"}]
    raw_text = (library.path / paths[0]).read_text(encoding="utf-8")
    raw_body = frontmatter.split(raw_text)[1]
    assert first["content_sha256"] == hashlib.sha256(raw_body.encode("utf-8")).hexdigest()
    record_path = client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["kind"] == "search" and record["run_id"] == body["run_id"]
    assert record["retrieval"]["libraries"][0]["wiki"] == {
        "queries": ["年假"],
        "hits": 1,
        "verified_refs": 2,
    }


def test_a_natural_language_question_falls_to_its_split_words(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "现在的年假有几天？")] = []
    fake.results[(collection, "年假")] = [replay(collection, "references/annual-leave.md", 10, 10, 3)]
    body = search(client, library_id, "现在的年假有几天？")
    assert body["queries"] == ["现在的年假有几天？", "年假"]
    assert len(body["hits"]) == 1


def test_split_query_follows_the_rules_of_the_design():
    corpus = "财年报告显示，营业利润增长。现在的年假规定是十天。"
    assert split_query("微软2024财年的营业利润是多少", corpus) == ["营业利润", "财年"]
    assert split_query("现在的年假有几天", "现在年假有假期的规定，现在的规定是十天。") == ["年假"]
    assert split_query("现在的年假有几天", "现在的年假规定是十天，现在年假有规定。") == ["年假"]
    assert split_query("完全不相关的话", "另一段文字") == []
    # 两个两字组在语料里各自出现，但接起来以后不连着出现：不接。
    corpus = "营业和利润是两回事。"
    assert split_query("营业利润", corpus) == ["营业", "利润"]


def test_multiple_words_are_merged_by_rank_and_index_hits_are_ignored(searched):
    client, library_id, library, fake, paths = searched
    for slug, title, words in (
        ("a", "甲", "营业利润很大"),
        ("b", "乙", "财年报告"),
        ("c", "丙", "营业利润和财年都有"),
    ):
        text = f'---\ntitle: "{title}"\ncategory: "reference"\n---\n\n# {title}\n\n{words}\n'
        write_article(library, f"wiki/references/{slug}.md", text)
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "营业利润 财年")] = [
        replay(collection, "_index.md", 1, 1, 1, title="索引"),
    ]
    fake.results[(collection, "营业利润")] = [
        replay(collection, "references/a.md", 6, 6, 1),
        replay(collection, "references/b.md", 6, 6, 1),
        replay(collection, "references/c.md", 6, 6, 1),
    ]
    fake.results[(collection, "财年")] = [
        replay(collection, "references/b.md", 6, 6, 1),
        replay(collection, "references/a.md", 6, 6, 1),
    ]
    body = search(client, library_id, "营业利润 财年", top_k=2)
    # 原样搜只命中 _index.md，等于没有结果，进第二步；每列去掉 _index.md 后轮流合并。
    assert body["hits"][0]["document"]["filename"] == "wiki/references/a.md"
    assert body["hits"][0]["original_rank"] == 1
    assert body["hits"][1]["document"]["filename"] == "wiki/references/b.md"
    assert body["hits"][1]["original_rank"] == 1
    assert len(body["hits"]) == 2  # 截到 top_k


def test_the_range_step_takes_only_citations_whose_markers_fall_inside(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [
        replay(collection, "references/annual-leave.md", 10, 10, 1, body="年假")
    ]
    body = search(client, library_id, "年假")
    hit = body["hits"][0]
    assert hit["mapping_status"] == "mapped"
    assert hit["source_count"] == 1
    assert [ref["cited_by"][0]["key"] for ref in hit["source_refs"]] == ["k1"]


def test_a_hit_in_the_header_takes_the_whole_article_and_after_takes_next_ten_lines(searched):
    client, library_id, library, fake, paths = searched
    # 文件头多三行，让两个标记都落在文件头范围结束 10 行以后：退到整篇，取两条。
    article = standard_article(paths).replace(
        'category: "reference"\n', 'category: "reference"\ntags: []\naliases: []\nsummary: "x"\n'
    )
    write_article(library, "wiki/references/annual-leave.md", article)
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [
        replay(collection, "references/annual-leave.md", 2, 1, 1, title="QMD 标题")
    ]
    header = search(client, library_id, "年假")["hits"][0]
    assert header["title"] == "年假规定"
    assert header["mapping_status"] == "mapped"
    assert header["source_count"] == 2
    # 范围落在没有标记的正文上（第 12 行），k1 在第 13 行，k2 在第 15 行，都在 10 行以内。
    fake.results[(collection, "年假")] = [replay(collection, "references/annual-leave.md", 12, 12, 1)]
    after = search(client, library_id, "年假")["hits"][0]
    assert after["mapping_status"] == "mapped"
    assert after["source_count"] == 2


def test_a_marker_after_the_tenth_line_is_not_taken_by_the_after_step(searched):
    client, library_id, library, fake, paths = searched
    markers = "".join(f"第 {number} 行是正文。\n\n" for number in range(1, 8))
    text = (
        "---\n"
        'title: "边界"\n'
        'category: "reference"\n'
        f'sources: ["{paths[0]}"]\n'
        "---\n"
        "\n"
        "# 边界\n"
        "\n"
        + markers
        + "全职员工每年享有十天年假，按入职日期折算。[^k1]\n\n"
        + f'[^k1]: "全职员工每年享有十天年假，按入职日期折算。" — [年假](<{paths[0]}#L1>)\n'
    )
    write_article(library, "wiki/references/boundary.md", text)
    lines = text.split("\n")
    marker_line = next(
        number for number, line in enumerate(lines, start=1) if "[^k1]" in line and "]: " not in line
    )
    collection = f"lib-{library.config().get('wiki_id')}"
    # 范围结束在第 marker_line - 10 行：标记在结束之后 10 行，取到。
    end = marker_line - 10
    fake.results[(collection, "边界")] = [replay(collection, "references/boundary.md", end, end, 1)]
    hit = search(client, library_id, "边界")["hits"][0]
    assert hit["mapping_status"] == "mapped" and hit["source_count"] == 1
    # 范围结束在第 marker_line - 11 行：10 行以内没有标记，退到整篇，仍取到 k1。
    end = marker_line - 11
    fake.results[(collection, "边界")] = [replay(collection, "references/boundary.md", end, end, 1)]
    hit = search(client, library_id, "边界")["hits"][0]
    assert hit["mapping_status"] == "mapped" and hit["source_count"] == 1


def test_a_failed_citation_in_the_chosen_range_makes_it_partial(searched):
    client, library_id, library, fake, paths = searched
    write_article(
        library,
        "wiki/references/annual-leave.md",
        standard_article(paths).replace('加班需要部门负责人批准。" — ', '这句不在来源里面。" — '),
    )
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [replay(collection, "references/annual-leave.md", 10, 10, 3)]
    body = search(client, library_id, "年假")
    hit = body["hits"][0]
    assert hit["mapping_status"] == "partial"
    assert hit["source_count"] == 1
    assert len(hit["source_refs"]) == 1
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json").read_text()
    )
    assert record["retrieval"]["rejected"] == [
        {
            "path": paths[1],
            "key": "k2",
            "code": "quote_not_found",
            "selection": "range",
        }
    ]


def test_an_unreadable_article_stays_in_the_hits_as_missing(searched):
    client, library_id, library, fake, paths = searched
    broken = (
        "---\n"
        'title: "坏文章"\n'
        'category: "reference"\n'
        "---\n"
        "\n"
        "# 坏文章\n"
        "\n"
        "年假[^k1]\n"
        "\n"
        "[^k1]: 这行脚注定义写坏了\n"
    )
    write_article(library, "wiki/references/broken.md", broken)
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [replay(collection, "references/broken.md", 8, 8, 1)]
    body = search(client, library_id, "年假")
    assert body["fallback"] is True  # 没有一条命中带核对通过的引用
    hit = body["hits"][0]
    assert hit["mapping_status"] == "missing"
    assert hit["source_refs"] == []
    assert hit["title"] == "坏文章"
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json").read_text()
    )
    assert record["retrieval"]["article_errors"][0]["code"] == "invalid_citation"
    assert record["retrieval"]["article_errors"][0]["path"] == "wiki/references/broken.md"


def test_end_line_is_clamped_and_the_snippet_has_no_hunk_line(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [
        {
            "file": f"qmd://{collection}/references/annual-leave.md",
            "line": 13,
            "score": 0,
            "title": "x",
            "snippet": "没有 @@ 的一行\n正文",
        }
    ]
    hit = search(client, library_id, "年假")["hits"][0]
    assert hit["document"]["start_line"] == 13  # 没有 @@ 时范围就是 line 那一行
    assert hit["document"]["end_line"] == 13
    assert hit["snippet"] == "正文"
    fake.results[(collection, "年假")] = [replay(collection, "references/annual-leave.md", 13, 10, 100)]
    hit = search(client, library_id, "年假")["hits"][0]
    lines = (library.path / "wiki/references/annual-leave.md").read_text(encoding="utf-8").split("\n")
    total = len(lines[:-1]) if lines[-1] == "" else len(lines)
    assert hit["document"]["end_line"] == total


def test_twelve_verified_citations_are_ten_in_source_refs_and_twelve_counted(searched):
    client, library_id, library, fake, paths = searched
    body = "\n".join(f"第 {number} 行的原文写的是规章制度。" for number in range(1, 13)) + "\n"
    source_path = upload(client, library_id, "many-lines.md", body)
    markers, definitions, sources = [], [], []
    for number in range(1, 13):
        key = f"k{number}"
        quote = f"第 {number} 行的原文写的是规章制度。"
        markers.append(f"{quote}[^{key}]")
        definitions.append(f'[^{key}]: "{quote}" — [原文](<{source_path}#L{number}>)')
        sources.append(source_path)
    text = (
        "---\n"
        'title: "十二引用"\n'
        'category: "reference"\n'
        f"sources: {json.dumps(sources)}\n"
        "---\n"
        "\n"
        "# 十二引用\n"
        "\n" + "\n\n".join(markers) + "\n\n" + "\n".join(definitions) + "\n"
    )
    write_article(library, "wiki/references/many.md", text)
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "十二引用")] = [replay(collection, "references/many.md", 9, 9, 30)]
    hit = search(client, library_id, "十二引用")["hits"][0]
    assert hit["source_count"] == 12
    assert len(hit["source_refs"]) == 10


def test_a_modified_raw_body_is_rejected_and_the_library_falls_back_to_raw(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    raw_path = library.path / paths[0]
    raw_path.write_text(
        raw_path.read_text(encoding="utf-8").replace("十天年假", "十二天年假"), encoding="utf-8"
    )
    other = library.path / paths[1]
    other.write_text(other.read_text(encoding="utf-8").replace("部门负责人", "部门经理"), encoding="utf-8")
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [replay(collection, "references/annual-leave.md", 10, 10, 3)]
    raw_collection = f"raw-{library.config().get('wiki_id')}"
    offset = offset_of(library, paths[0])
    fake.results[(raw_collection, "年假")] = [
        replay(raw_collection, paths[0].split("/", 1)[1], offset + 1, offset + 1, 1)
    ]
    body = search(client, library_id, "年假")
    assert body["fallback"] is True
    wiki_hit, raw_hit = body["hits"]
    assert wiki_hit["layer"] == "wiki" and wiki_hit["mapping_status"] == "missing"
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json").read_text()
    )
    assert any(entry["code"] == "content_hash_mismatch" for entry in record["retrieval"]["rejected"])
    assert raw_hit["layer"] == "raw"
    assert raw_collection in fake.registered


# -- the raw layer -----------------------------------------------------------------------------


def test_raw_fallback_gives_the_lines_around_the_match_and_a_header_takes_twenty(searched):
    client, library_id, library, fake, paths = searched
    long_path = upload(
        client,
        library_id,
        "long.md",
        "\n".join(f"第 {number} 行写的是规章制度。" for number in range(1, 26)) + "\n",
    )
    raw_collection = f"raw-{library.config().get('wiki_id')}"
    offset = offset_of(library, long_path)
    rel = long_path.split("/", 1)[1]
    fake.results[(raw_collection, "规章制度")] = [replay(raw_collection, rel, offset + 12, offset + 10, 5)]
    body = search(client, library_id, "规章制度")
    assert body["fallback"] is True
    hit = body["hits"][0]
    assert hit["layer"] == "raw" and hit["mapping_status"] == "mapped"
    assert hit["category"] is None and hit["updated"] is None and hit["needs_recompile"] is None
    ref = hit["source_refs"][0]
    assert ref["start_line"] == 10 and ref["end_line"] == 14
    assert ref["text"].split("\n") == [f"第 {number} 行写的是规章制度。" for number in range(10, 15)]
    assert hit["document"]["start_line"] == 10 + offset
    assert hit["document"]["match_line"] == offset + 12
    assert ref["page"] is None
    # 命中文件头：取正文前 20 行。
    fake.results[(raw_collection, "规章制度")] = [replay(raw_collection, rel, 1, 1, 2)]
    header = search(client, library_id, "规章制度")["hits"][0]
    assert header["source_refs"][0]["start_line"] == 1
    assert header["source_refs"][0]["end_line"] == 20
    assert len(header["source_refs"][0]["text"].split("\n")) == 20


def test_raw_reader_requires_a_current_matching_snapshot():
    path = "raw/notes/leave.md"
    record = {"path": path, "source_id": "source", "status": "current", "content_sha256": "digest"}
    library = MagicMock()
    library.revision.return_value = 3
    library.source_versions.return_value = {path: 2}
    library.record_and_bytes.return_value = record, b"body", {}
    approval = MagicMock(return_value={"effective": True})
    read = files_search._raw_reader(approval, library, "library", 3, {path: record})
    assert read(path) == (b"body", {})
    approval.assert_called_once_with("library", "source", 2)

    approval.return_value = {"effective": False}
    assert read(path) is None
    approval.return_value = {"effective": True}
    library.record_and_bytes.return_value = {**record, "content_sha256": "different"}, b"other", {}
    assert read(path) is None
    library.record_and_bytes.return_value = record, b"body", {}
    library.revision.return_value = 4
    assert read(path) is None


@pytest.mark.parametrize("direct", [True, False])
def test_raw_uses_only_valid_hits_before_splitting_and_merging(searched, monkeypatch, direct):
    client, library_id, library, fake, paths = searched
    collection = f"raw-{library_id}"
    query = "年假 加班？"
    allowed = {r["source_id"] for r in library.sources()}
    pending = upload(client, library_id, "pending.md", "年假 加班\n")

    def approval(wiki_id, source_id, version):
        return {"effective": source_id in allowed}

    monkeypatch.setattr(files_search, "search_admission", lambda request: approval)
    blocked, leave, overtime = [
        replay(collection, path.removeprefix("raw/"), 1, 1, 1) for path in (pending, *paths)
    ]
    fake.results[collection, query] = [blocked, overtime] if direct else [blocked, blocked]
    fake.results[collection, "年假"] = [blocked, leave]
    fake.results[collection, "加班"] = [overtime, leave]
    body = search(client, library_id, query, top_k=2)
    expected = [query] if direct else [query, "年假", "加班"]
    assert body["queries"] == expected
    assert [word for name, word, limit in fake.searches if name == collection and limit == 2] == expected
    assert [hit["document"]["filename"] for hit in body["hits"]] == ([paths[1]] if direct else paths)
    assert [hit["original_rank"] for hit in body["hits"]] == ([2] if direct else [2, 1])


def test_raw_scope_controls_words_hits_and_record(searched, monkeypatch):
    client, library_id, library, fake, paths = searched
    collection = f"raw-{library_id}"
    query = "年假，星河密令？"
    kept = paths[0]
    line = offset_of(library, kept) + 1
    hit = replay(collection, kept.removeprefix("raw/"), line, line, 1, body=LEAVE.splitlines()[0])
    fake.results[collection, "年假"] = [hit]
    allowed = {r["source_id"] for r in library.sources()}

    def approval(wiki_id, source_id, version):
        assert wiki_id == library_id and version > 0
        return {"effective": source_id in allowed}

    monkeypatch.setattr(files_search, "search_admission", lambda request: approval)
    clean = search(client, library_id, query)
    assert clean["queries"] == [query, "年假"]
    assert clean["hits"][0]["source_refs"][0]["start_line"] == 1
    assert clean["hits"][0]["source_refs"][0]["text"] == LEAVE.rstrip()

    excluded = [
        upload(client, library_id, f"{state}.md", f"星河密令 {state} private-copy\n")
        for state in ("pending", "rejected", "revoked")
    ]
    broken = "raw/notes/broken-private.md"
    write_article(library, broken, "---\ninvalid: [\n---\n星河密令\n")
    excluded.extend([broken, "raw/notes/deleted-private.md"])
    stale = [replay(collection, path.removeprefix("raw/"), 1, 1, 1, body="private-copy") for path in excluded]
    fake.results[collection, "年假"] = [*stale, hit]
    fake.searches.clear()
    mixed = search(client, library_id, query, top_k=10)
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{mixed['run_id']}.json").read_text()
    )
    raw = record["retrieval"]["libraries"][0]["raw"]
    assert mixed["query"] == record["query"] == query
    assert [word for name, word, _ in fake.searches if name == collection] == clean["queries"]
    assert mixed["queries"] == record["queries"] == raw["queries"] == clean["queries"]
    assert record["retrieval"]["warnings"] == []
    assert raw["hits"] == 1
    assert [h["document"]["filename"] for h in mixed["hits"]] == [kept]
    # Uploads advance the library revision even when the admitted original stays the same.
    expected = clean["hits"][0]["source_refs"][0]
    assert mixed["hits"][0]["source_refs"] == [{**expected, "version": library.revision()}]
    assert mixed["hits"][0]["snippet"] == LEAVE.splitlines()[0]
    for forbidden in [*excluded, "private-copy"]:
        assert forbidden not in json.dumps([mixed, record])


def test_raw_damaged_and_deleted_paths_stay_out_of_warnings(searched, monkeypatch):
    client, library_id, library, fake, paths = searched
    collection = f"raw-{library_id}"
    broken = "raw/notes/broken-private.md"
    write_article(library, broken, "---\ninvalid: [\n---\n正文\n")
    fake.results[collection, "正文"] = [
        replay(collection, name, 1, 1, 1) for name in ("notes/broken-private.md", "notes/deleted.md")
    ]
    monkeypatch.setattr(files_search, "search_admission", lambda request: lambda *args: {"effective": False})
    body = search(client, library_id, "正文")
    assert body["hits"] == []
    assert body_retrieval_warnings(client, body) == []


def test_raw_same_name_is_scoped_to_each_library(searched, monkeypatch):
    client, library_id, library, fake, paths = searched
    other_id = client.post("/v1/libraries", json={"name": "other", "title": "另一库"}).json()["id"]
    other_path = upload(client, other_id, "leave.md", "年假 private-copy\n")
    assert other_path == paths[0]
    for uid, snippet in [(library_id, "年假"), (other_id, "private-copy")]:
        collection = f"raw-{uid}"
        fake.results[collection, "年假"] = [
            replay(collection, other_path.removeprefix("raw/"), 1, 1, 1, body=snippet)
        ]

    def approval(wiki_id, source_id, version):
        return {"effective": wiki_id == library_id}

    monkeypatch.setattr(files_search, "search_admission", lambda request: approval)
    response = client.post("/v1/search", json={"query": "年假", "library_ids": [other_id, library_id]})
    assert response.status_code == 200
    assert [hit["library_id"] for hit in response.json()["hits"]] == [library_id]
    assert "private-copy" not in response.text


def test_raw_admission_failure_stops_search(searched, monkeypatch):
    client, library_id, library, fake, paths = searched

    def unavailable(*args):
        raise RuntimeError("approval lookup failed")

    monkeypatch.setattr(files_search, "search_admission", lambda request: unavailable)
    response = client.post(SEARCH.format(library_id=library_id), json={"query": "年假？"})
    assert response.status_code == 500
    assert "approval lookup failed" not in response.text
    assert not list(client.app.state.runtime_dir.glob("runs/search-*.json"))


def test_raw_stale_snippet_at_an_admitted_path(searched, monkeypatch):
    client, library_id, library, fake, paths = searched
    collection = f"raw-{library_id}"
    line = offset_of(library, paths[0]) + 1
    fake.results[collection, "年假"] = [
        replay(collection, paths[0].removeprefix("raw/"), line, line, 1, body="private-copy")
    ]
    monkeypatch.setattr(files_search, "search_admission", lambda request: lambda *args: {"effective": True})
    body = search(client, library_id)
    assert body["hits"][0]["source_refs"][0]["text"] == LEAVE.rstrip()
    record = (client.app.state.runtime_dir / "runs" / f"search-{body['run_id']}.json").read_text()
    assert "private-copy" not in json.dumps(body)
    assert "private-copy" not in record


def test_a_raw_file_that_cannot_be_read_is_skipped_with_a_warning(searched):
    client, library_id, library, fake, paths = searched
    broken = "---\nthis is: [not valid\n---\n\n正文\n"
    write_article(library, "raw/notes/broken.md", broken)
    raw_collection = f"raw-{library.config().get('wiki_id')}"
    fake.results[(raw_collection, "正文")] = [replay(raw_collection, "notes/broken.md", 5, 5, 1)]
    body = search(client, library_id, "正文")
    assert body["hits"] == []
    assert body["fallback"] is True
    record = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json").read_text()
    )
    assert any("broken.md" in warning for warning in record["retrieval"]["warnings"])


def test_fallback_without_a_raw_directory_has_no_raw_hits_and_is_still_fallback(searched):
    client, library_id, library, fake, paths = searched
    for path in sorted((library.path / "raw").rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    (library.path / "raw").rmdir()
    body = search(client, library_id, "年假")
    assert body["fallback"] is True
    assert body["hits"] == []
    assert not any(name.startswith("raw-") for name in fake.registered)


def test_an_uncommitted_edit_of_the_article_brings_an_update_and_a_new_record(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    collection = f"lib-{library.config().get('wiki_id')}"
    fake.results[(collection, "年假")] = [replay(collection, "references/annual-leave.md", 10, 10, 3)]
    search(client, library_id, "年假")
    updates = len(fake.only("update"))
    article = library.path / "wiki/references/annual-leave.md"
    article.write_text(article.read_text(encoding="utf-8") + "\n手改的一行。\n", encoding="utf-8")
    before = json.loads((client.app.state.qmd_home / "state.json").read_text(encoding="utf-8"))
    search(client, library_id, "年假")
    assert len(fake.only("update")) == updates + 1
    after = json.loads((client.app.state.qmd_home / "state.json").read_text(encoding="utf-8"))
    assert after[collection] != before[collection]


# -- what is refused ---------------------------------------------------------------------------


def test_bad_input_is_422_and_missing_or_archived_library_is_404_or_409(searched):
    client, library_id, library, fake, paths = searched
    place = SEARCH.format(library_id=library_id)
    for body in (
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 501},
        {"query": "年假", "top_k": 0},
        {"query": "年假", "top_k": 21},
        {"query": "年假", "unknown": 1},
        {},
    ):
        answer = client.post(place, json=body)
        assert answer.status_code == 422, (body, answer.text)
        assert answer.json()["type"].endswith("invalid-input")
    nowhere = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
    assert client.post(SEARCH.format(library_id=nowhere), json={"query": "年假"}).status_code == 404
    revision = client.get(f"/v1/libraries/{library_id}").headers["etag"].strip('"')
    client.post(f"/v1/libraries/{library_id}/archive", headers={"If-Match": f'"{revision}"'})
    assert client.post(place, json={"query": "年假"}).status_code == 409


def test_a_qmd_failure_falls_back_with_a_record(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    fake.fail_search = True
    answer = client.post(SEARCH.format(library_id=library_id), json={"query": "年假"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["fallback"] is True
    assert body["qmd_unavailable"] is True
    assert body["index_missing"] is False
    assert body["hits"] == []
    assert body["run_id"]
    runs = client.app.state.settings.runtime_dir / "runs"
    record = json.loads((runs / f"search-{body['run_id']}.json").read_text(encoding="utf-8"))
    assert any("search failed" in warning for warning in record["retrieval"]["warnings"])


def test_a_stopped_qmd_falls_back_with_markers(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    fake.available = False
    body = search(client, library_id, "年假")
    assert body["fallback"] is True
    assert body["qmd_unavailable"] is True
    assert body["index_missing"] is False
    assert body["hits"] == []


def test_index_missing_is_marked_and_cleared_after_it_is_built(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    wiki_id = str(library.config().get("wiki_id"))
    collection = f"lib-{wiki_id}"
    fake.results[(collection, "年假")] = [
        replay(collection, "references/annual-leave.md", 10, 10, 3, body="全职员工每年享有十天年假")
    ]
    first = search(client, library_id, "年假")
    assert first["index_missing"] is True
    assert first["qmd_unavailable"] is False
    second = search(client, library_id, "年假")
    assert second["index_missing"] is False
    assert second["fallback"] is False


# -- one bad file does not sink the search (LL-188-5) -------------------------------------------


def body_retrieval_warnings(client, body):
    runs = client.app.state.settings.runtime_dir / "runs" / f"search-{body['run_id']}.json"
    record = json.loads(runs.read_text(encoding="utf-8"))
    return record["retrieval"]["warnings"]


def test_an_unreadable_wiki_file_is_a_missing_hit_not_a_500(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    broken = library.path / "wiki" / "references" / "broken.md"
    broken.write_bytes(b"\xff\xfe\xfd not utf-8")
    wiki_id = str(library.config().get("wiki_id"))
    collection = f"lib-{wiki_id}"
    fake.results[(collection, "年假")] = [
        replay(collection, "references/broken.md", 1, 1, 1, body="\xff"),
        replay(collection, "references/annual-leave.md", 10, 10, 3, body="全职员工每年享有十天年假"),
    ]

    response = client.post(SEARCH.format(library_id=library_id), json={"query": "年假"})

    assert response.status_code == 200, response.text
    body = response.json()
    by_name = {hit["document"]["filename"]: hit for hit in body["hits"]}
    broken_hit = by_name["wiki/references/broken.md"]
    assert broken_hit["mapping_status"] == "missing"
    assert broken_hit["source_refs"] == []
    good_hit = by_name["wiki/references/annual-leave.md"]
    assert good_hit["mapping_status"] == "mapped" and good_hit["source_refs"]
    warnings = body_retrieval_warnings(client, body)
    assert any("wiki/references/broken.md" in warning for warning in warnings)


def test_a_symlink_in_the_wiki_is_not_followed(searched, tmp_path):
    client, library_id, library, fake, paths = searched
    outside = tmp_path / "outside.md"
    outside.write_text("库外的机密。", encoding="utf-8")
    link = library.path / "wiki" / "references" / "link.md"
    link.symlink_to(outside)
    wiki_id = str(library.config().get("wiki_id"))
    collection = f"lib-{wiki_id}"
    fake.results[(collection, "年假")] = [
        replay(collection, "references/link.md", 1, 1, 1, body="库外的机密。")
    ]

    response = client.post(SEARCH.format(library_id=library_id), json={"query": "年假"})

    assert response.status_code == 200, response.text
    body = response.json()
    hit = body["hits"][0]
    # the excerpt is not read from the linked file: no source refs, and a warning says why
    assert hit["mapping_status"] == "missing" and hit["source_refs"] == []
    warnings = body_retrieval_warnings(client, body)
    assert any("wiki/references/link.md" in warning for warning in warnings)


def test_an_unreadable_file_in_the_layer_is_skipped_when_splitting_words(searched):
    client, library_id, library, fake, paths = searched
    write_article(library, "wiki/references/annual-leave.md", standard_article(paths))
    broken = library.path / "wiki" / "references" / "broken.md"
    broken.write_bytes(b"\xff\xfe\xfd not utf-8")
    # no direct hit: the query falls back to the three steps, which read the whole layer
    fake.results = {}

    response = client.post(SEARCH.format(library_id=library_id), json={"query": "tendays"})

    assert response.status_code == 200, response.text


def test_invalid_qmd_hits_do_not_become_empty_or_foreign_results(searched):
    client, library_id, library, fake, paths = searched
    name = f"lib-{library.config()['wiki_id']}"
    for row in (None, {}, replay("foreign", "other.md", 2, 1, 2), replay(name, "a.md", False, 1, 2)):
        fake.results[(name, "年假")] = [row]
        body = search(client, library_id)
        assert body["qmd_unavailable"] and not body["hits"]
