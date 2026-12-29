"""The search pages (LL-208): the form on the library page, the ``/search`` page and the page of
the results, whose hits and source links agree with the JSON interface.

No database, no real QMD, no model: the same fakes as ``test_pages_actions`` and
``test_files_search`` answer.
"""

import re

import pytest
from test_ask import LEAVE, article, wiki_hit, write_article
from test_ask import ScriptedModel as AskModel
from test_files_search import SearchQmd, offset_of, replay, upload
from test_pages import hrefs, query_of
from test_pages_actions import make_client, post

from lore_library.files_index import collection_names
from lore_library.page import views


@pytest.fixture
def search_env(tmp_path, monkeypatch):
    fake = SearchQmd()
    model = AskModel()
    with make_client(tmp_path, monkeypatch, qmd=fake, model=model) as client:
        made = client.post("/v1/libraries", json={"name": "attendance", "title": "考勤和休假"})
        library_id = made.json()["id"]
        paths = [upload(client, library_id, "leave.md", LEAVE)]
        library = client.app.state.libraries.get(library_id)
        write_article(library, article(paths))
        collection = wiki_hit(library, fake)
        yield client, library_id, library, fake, paths, collection


def test_the_search_page_has_the_form_and_the_library_page_links_to_it(search_env):
    client, library_id, *_ = search_env
    page = client.get(f"/page/libraries/{library_id}/search")
    assert page.status_code == 200, page.text
    assert 'name="query"' in page.text
    assert 'name="top_k"' in page.text
    assert page.text.count("<option") == 3
    library = client.get(f"/page/libraries/{library_id}")
    assert library.status_code == 200, library.text
    assert any(
        href.endswith("/search") and href.startswith(f"/page/libraries/{library_id}")
        for href in re.findall(r'action="([^"]*)"', library.text)
    )


def test_the_result_page_agrees_with_the_api(search_env):
    client, library_id, library, fake, paths, collection = search_env
    api = client.post(f"/v1/libraries/{library_id}/search", json={"query": "年假"}).json()
    response = post(client, f"/page/libraries/{library_id}/search", data={"query": "年假"})
    assert response.status_code == 200, response.text
    page = response.text
    assert len(re.findall(r'class="hit"', page)) == len(api["hits"])
    assert "检索词：年假" in page
    assert "实际查的词：年假" in page
    assert f"找到 {len(api['hits'])} 条" in page
    article_path = api["hits"][0]["document"]["filename"]
    assert "年假规定" in page
    assert any(query_of(href).get("path") == article_path for href in hrefs(page))
    ref = api["hits"][0]["source_refs"][0]
    hits = [
        href
        for href in hrefs(page)
        if query_of(href).get("path") == ref["path"]
        and query_of(href).get("start") == str(ref["start_line"])
        and query_of(href).get("end") == str(ref["end_line"])
    ]
    assert hits, page
    assert all(href.endswith(f"#L{ref['file_line_start']}") for href in hits)


def test_the_raw_fallback_is_said_and_linked_to_the_source_lines(search_env):
    client, library_id, library, fake, paths, collection = search_env
    fake.results[(collection, "规章制度")] = []
    long_path = upload(
        client,
        library_id,
        "long.md",
        "\n".join(f"第 {number} 行写的是规章制度。" for number in range(1, 26)) + "\n",
    )
    _, raw_collection = collection_names(library.config().get("wiki_id"))
    offset = offset_of(library, long_path)
    rel = long_path.split("/", 1)[1]
    fake.results[(raw_collection, "规章制度")] = [replay(raw_collection, rel, offset + 12, offset + 10, 5)]
    api = client.post(f"/v1/libraries/{library_id}/search", json={"query": "规章制度"}).json()
    assert api["fallback"] is True
    response = post(client, f"/page/libraries/{library_id}/search", data={"query": "规章制度"})
    assert response.status_code == 200, response.text
    page = response.text
    assert "改在原文里找了" in page
    assert "原文" in page
    ref = api["hits"][0]["source_refs"][0]
    hits = [
        href
        for href in hrefs(page)
        if query_of(href).get("path") == ref["path"] and query_of(href).get("start") == str(ref["start_line"])
    ]
    assert hits, page
    assert all(href.endswith(f"#L{ref['file_line_start']}") for href in hits)


def test_a_search_without_hits_says_so(search_env):
    client, library_id, library, fake, _paths, collection = search_env
    fake.results[(collection, "没有的词")] = []
    response = post(client, f"/page/libraries/{library_id}/search", data={"query": "没有的词"})
    assert response.status_code == 200, response.text
    assert "找到 0 条" in response.text
    assert 'class="hit"' not in response.text


@pytest.mark.parametrize("document", [{}, {"filename": ""}])
def test_a_wiki_hit_without_a_filename_is_plain_text(document):
    head = views._hit_head("lib-1", {"layer": "wiki", "title": "无文件名的文章", "document": document})
    assert "无文件名的文章" in head
    assert "href=" not in head


def test_the_query_and_the_snippet_are_escaped(search_env, tmp_path):
    client, library_id, library, fake, _paths, collection = search_env
    query = "<script>alert(1)</script>"
    fake.results[(collection, query)] = []
    fake.results[(collection, "词")] = [
        replay(collection, "references/annual-leave.md", 11, 11, 1, body="片段<script>x</script>")
    ]
    response = post(client, f"/page/libraries/{library_id}/search", data={"query": query, "top_k": "5"})
    assert response.status_code == 200, response.text
    page = response.text
    assert "<script" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    again = re.search(r'name="query"[^>]*value="([^"]*)"', page)
    assert again is not None and "alert" in again.group(1)
    hit = post(client, f"/page/libraries/{library_id}/search", data={"query": "词"})
    assert hit.status_code == 200, hit.text
    assert "<script" not in hit.text
    assert "&lt;script&gt;x&lt;/script&gt;" in hit.text
    marked = upload(client, library_id, "marked.md", "第 1 行。\n第 2 行有词。\n")
    bad_article = "\n".join(
        [
            "---",
            'title: "<b>坏标题</b>&<i>"',
            'category: "reference"',
            f'sources: ["{marked}"]',
            'updated: "2026-12-20"',
            "---",
            "",
            "# <b>坏标题</b>&<i>",
            "",
            "有词的正文。",
        ]
    )
    write_article(library, bad_article, path="wiki/references/bad-title.md")
    fake.results[(collection, "坏词")] = [replay(collection, "references/bad-title.md", 11, 11, 1)]
    raw = post(client, f"/page/libraries/{library_id}/search", data={"query": "坏词", "top_k": "5"})
    assert raw.status_code == 200, raw.text
    assert "<b>" not in raw.text and "<i>" not in raw.text
    assert "&lt;b&gt;坏标题&lt;/b&gt;&amp;&lt;i&gt;" in raw.text
    assert str(tmp_path) not in raw.text
    assert str(library.path) not in raw.text


def test_bad_form_input_is_a_422_page(search_env):
    client, library_id, *_ = search_env
    place = f"/page/libraries/{library_id}/search"
    for data in ({"query": ""}, {"query": "年假", "top_k": "99"}, {"query": "年假", "top_k": "abc"}):
        response = post(client, place, data=data)
        assert response.status_code == 422, (data, response.text)
        assert "invalid-input" in response.text


def test_a_qmd_failure_is_a_fallback_page(search_env):
    client, library_id, library, fake, _paths, _collection = search_env
    fake.fail_search = True
    response = post(client, f"/page/libraries/{library_id}/search", data={"query": "年假"})
    assert response.status_code == 200, response.text
    assert "QMD 不可用，这次检索回退了" in response.text
    assert "找到 0 条" in response.text


def test_the_search_form_takes_only_the_same_origin(search_env):
    client, library_id, *_ = search_env
    cross = client.post(
        f"/page/libraries/{library_id}/search",
        data={"query": "年假"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert cross.status_code == 403
    assert "状态码：403" in cross.text
