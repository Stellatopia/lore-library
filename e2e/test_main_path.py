"""The first browser scenario: from an empty library to a cited line of the uploaded source.

One test runs the seven steps in order on the pages of an isolated ``files`` storage service:
create a library, upload the synthetic source, compile, open the new article, search, ask, and
click the reference. Each step also reads the backend through a separate HTTP client without a
cookie. It runs only when ``LORE_E2E_LIVE=1`` and ``LORE_E2E_BASE_URL`` names a loopback service;
otherwise the whole test is skipped. The real run is done by a person on a local machine.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from e2e.support import (
    QUESTION,
    SEARCH_WORD,
    SOURCE_FILE,
    STEP_TIMEOUT_S,
    STEPS,
    StepLedger,
    body_lines,
    check_ask_run,
    check_cited_by,
    check_index_status,
    check_page_answer,
    check_reference_identity,
    check_reference_lines,
    count_body_lines,
    fact_marker,
    library_id_from_url,
    new_wiki_hits,
    query_of,
    resolve_link,
    run_id_in_page,
    supported_facts,
)


def _step_ms():
    return STEP_TIMEOUT_S * 1000


def _go_home_and_open_library(page, library_id, library_title):
    """Follow the header home link and the library title link back to the library page."""
    page.get_by_role("link", name="LoreLibrary", exact=True).click()
    page.wait_for_url(re.compile(r"/page/libraries$"), timeout=_step_ms())
    page.get_by_role("link", name=library_title, exact=True).click()
    page.wait_for_url(re.compile(rf"/page/libraries/{re.escape(library_id)}$"), timeout=_step_ms())


def _compile_timeout_state(verifier, library_id, before_revision, before_articles):
    try:
        library = verifier.get_json(f"/v1/libraries/{library_id}")
        items = verifier.get_json(f"/v1/libraries/{library_id}/wiki")["items"]
        new_paths = sorted({item["path"] for item in items} - before_articles)
        return (
            f"后端状态：库 revision {before_revision} -> {library.get('revision')}，"
            f"新增文章 {new_paths or '无'}"
        )
    except Exception as error:  # noqa: BLE001 - reporting must not hide the timeout
        return f"后端状态读取失败：{type(error).__name__}: {error}"


def _ask_timeout_state(page, verifier, library_id):
    try:
        revision = verifier.get_json(f"/v1/libraries/{library_id}")["revision"]
        backend = f"库 revision {revision}"
    except Exception as error:  # noqa: BLE001
        backend = f"后端读取失败：{type(error).__name__}: {error}"
    result_count = page.locator("section.ask-result").count()
    error_count = page.locator("section.error").count()
    return (
        f"页面地址 {page.url}，提问结果区 {result_count} 个，错误页 {error_count} 个，{backend}；"
        "未自动再点一次"
    )


def _claims_new_article(detail, source_path):
    sources = detail.get("frontmatter", {}).get("sources") or []
    checks = detail.get("checks") or []
    return source_path in sources and any(
        check.get("path") == source_path and check.get("ok") for check in checks
    )


@pytest.mark.e2e
def test_from_empty_library_to_a_cited_source_line(target, session):
    page = session.page
    verifier = target.verifier
    ledger = StepLedger(STEPS)

    source_bytes = SOURCE_FILE.read_bytes()
    source_text = source_bytes.decode("utf-8")
    source_sha = hashlib.sha256(source_bytes).hexdigest()
    source_lines = body_lines(source_text)
    source_line_count = count_body_lines(source_text)
    token = uuid.uuid4().hex[:8]
    library_name = f"e2e-stock-{token}"
    library_title = f"测试仓库存量 {token}"

    try:
        with ledger.step(STEPS[0]):
            page.goto(target.base_url, wait_until="load")
            page.wait_for_url(re.compile(r"/page/libraries$"), timeout=_step_ms())
            assert page.get_by_role("heading", name="知识库", exact=True).is_visible()
            assert "还没有库。" in page.locator("main").inner_text()
            page.get_by_label("名字").fill(library_name)
            page.get_by_label("标题").fill(library_title)
            page.get_by_role("button", name="新建库", exact=True).click()
            page.wait_for_url(re.compile(r"/page/libraries/[0-9a-fA-F-]{36}$"), timeout=_step_ms())
            library_id = library_id_from_url(page.url)
            assert page.get_by_role("heading", name=library_title, exact=True).is_visible()
            assert library_name in page.locator("main").inner_text()

            record = verifier.get_json(f"/v1/libraries/{library_id}")
            assert record["id"] == library_id
            assert record["name"] == library_name
            assert record["title"] == library_title
            assert record["status"] == "active"
            listing = verifier.get_json("/v1/libraries")
            assert any(item["id"] == library_id for item in listing["items"])

        with ledger.step(STEPS[1]):
            page.locator('input[type="file"]').set_input_files(str(SOURCE_FILE))
            page.get_by_role("button", name="上传", exact=True).click()
            page.wait_for_url(
                re.compile(rf"/page/libraries/{re.escape(library_id)}/view\?"),
                timeout=_step_ms(),
            )
            source_path = query_of(page.url).get("path", [None])[0]
            assert source_path is not None
            assert source_path.startswith("raw/articles/")
            assert source_path.endswith(".md")
            assert page.locator("article.file-view h1").text_content() == SOURCE_FILE.stem
            assert SEARCH_WORD in page.locator("div.source").inner_text()

            listed = verifier.get_json(f"/v1/libraries/{library_id}/sources")
            assert listed.get("next_offset") is None
            items = listed["items"]
            assert len(items) == 1
            source = items[0]
            assert source["path"] == source_path
            assert source["id"] == source_sha
            assert source["sha256"] == source_sha
            assert source["library_id"] == library_id
            assert source["filename"] == SOURCE_FILE.name
            assert source["format"] == "md"
            assert source["type"] == "articles"
            assert source["status"] == "current"
            assert source["line_count"] == source_line_count
            original = verifier.get(f"/v1/libraries/{library_id}/sources/{source['id']}/content")
            assert original.content == source_bytes
            read = verifier.source_lines(library_id, source["id"], 1, source_line_count)
            assert read["path"] == source_path
            assert [line["text"] for line in read["lines"]] == source_lines
            assert [line["line"] for line in read["lines"]] == list(range(1, source_line_count + 1))
            assert all(line["page"] is None for line in read["lines"])

        with ledger.step(STEPS[2]):
            _go_home_and_open_library(page, library_id, library_title)
            before_library = verifier.get_json(f"/v1/libraries/{library_id}")
            before_revision = before_library["revision"]
            before_articles = {
                item["path"] for item in verifier.get_json(f"/v1/libraries/{library_id}/wiki")["items"]
            }
            page.get_by_role("button", name="编译", exact=True).click(no_wait_after=True)
            try:
                page.wait_for_url(
                    re.compile(rf"/page/libraries/{re.escape(library_id)}/compile$"),
                    timeout=target.compile_timeout_s * 1000,
                )
            except PlaywrightTimeoutError as error:
                state = _compile_timeout_state(verifier, library_id, before_revision, before_articles)
                raise AssertionError(f"编译等待超时（{target.compile_timeout_s} 秒）：{state}") from error
            page.wait_for_selector("section.compile-result", timeout=_step_ms())
            assert page.locator(".compile-status").inner_text() == "状态：completed"
            written = re.fullmatch(r"写了 ([0-9]+) 篇", page.locator(".compile-written").inner_text())
            assert written is not None and int(written.group(1)) >= 1
            assert page.locator(".compile-refused").inner_text() == "没通过 0 篇"

            after_library = verifier.get_json(f"/v1/libraries/{library_id}")
            assert after_library["revision"] > before_revision
            after_articles = verifier.get_json(f"/v1/libraries/{library_id}/wiki")["items"]
            new_articles = [item for item in after_articles if item["path"] not in before_articles]
            assert new_articles, (
                f"编译后没有新增文章（revision {before_revision} -> {after_library['revision']}）"
            )
            new_article_paths = {item["path"] for item in new_articles}
            for item in new_articles:
                history = verifier.get_json(
                    f"/v1/libraries/{library_id}/history", params={"path": item["path"]}
                )
                assert history["exists"] is True
                assert history["commits"], f"新文章没有提交记录：{item['path']}"
                newest = history["commits"][0]
                assert newest["operation"] == "compile"
                assert newest["revision"] > before_revision
                assert newest["revision"] == after_library["revision"]

            candidates = []
            for item in new_articles:
                filename = item["path"].rsplit("/", 1)[-1]
                detail = verifier.get_json(f"/v1/libraries/{library_id}/wiki/{filename}")
                assert detail["path"] == item["path"]
                if _claims_new_article(detail, source_path):
                    candidates.append((item, detail))
            assert candidates, "这次编译的新文章没有引用刚上传的来源"
            candidates.sort(key=lambda pair: (SEARCH_WORD not in pair[1].get("text", ""), pair[0]["path"]))
            article_item, article_detail = candidates[0]
            article_path = article_item["path"]

        with ledger.step(STEPS[3]):
            page.get_by_role("link", name="回到库", exact=True).click()
            page.wait_for_url(re.compile(rf"/page/libraries/{re.escape(library_id)}$"), timeout=_step_ms())
            page.get_by_text("wiki/", exact=True).click()
            category = article_path.split("/")[1]
            page.get_by_text(f"{category}/", exact=True).click()
            filename = article_path.rsplit("/", 1)[-1]
            page.get_by_role("link", name=filename, exact=True).click()
            page.wait_for_url(
                re.compile(rf"/page/libraries/{re.escape(library_id)}/view\?"),
                timeout=_step_ms(),
            )
            assert query_of(page.url).get("path") == [article_path]
            expected_title = article_detail["frontmatter"].get("title") or filename
            assert page.locator("article.file-view h1").text_content() == expected_title
            viewed = verifier.get_json(f"/v1/libraries/{library_id}/wiki/{filename}")
            assert viewed["path"] == article_path
            assert viewed["slug"] == article_item["slug"]
            assert page.locator("table.citation-table tbody tr.citation-row").count() == len(
                article_detail["checks"]
            )
            assert any(check["path"] == source_path for check in article_detail["checks"]), (
                "文章页的出处里没有刚上传的来源"
            )

        with ledger.step(STEPS[4]):
            _go_home_and_open_library(page, library_id, library_title)
            page.get_by_label("检索词", exact=True).fill(SEARCH_WORD)
            page.get_by_role("button", name="检索", exact=True).click()
            page.wait_for_url(
                re.compile(rf"/page/libraries/{re.escape(library_id)}/search$"),
                timeout=_step_ms(),
            )
            page.wait_for_selector("section.search-result", timeout=_step_ms())
            assert page.locator(".search-query").inner_text() == f"检索词：{SEARCH_WORD}"
            search_run_id = run_id_in_page(page)
            search_run = verifier.run(search_run_id)
            hits = search_run.get("hits") or []
            wiki_hits = new_wiki_hits(
                search_run,
                library_id=library_id,
                query=SEARCH_WORD,
                new_article_paths=new_article_paths,
            )
            assert page.locator("article.hit").count() == len(hits)
            wiki_hit = wiki_hits[0]
            assert wiki_hit["title"] in page.locator("section.search-result").inner_text()
            references = wiki_hit.get("source_refs") or []
            assert references, "检索命中的新文章没有核对到原文出处"
            for ref in references:
                check_reference_identity(
                    ref,
                    library_id=library_id,
                    source_id=source["id"],
                    source_path=source_path,
                    label="检索出处",
                )
            search_ref = references[0]
            search_lines = verifier.source_lines(
                library_id,
                source["id"],
                search_ref["start_line"],
                search_ref["end_line"],
            )
            check_reference_lines(search_ref, search_lines, label="检索出处")
            index_status = verifier.get_json(f"/v1/libraries/{library_id}/index")
            check_index_status(index_status, library_id=library_id, article_count=len(after_articles))

        with ledger.step(STEPS[5]):
            page.get_by_role("link", name="回到库", exact=True).click()
            page.wait_for_url(re.compile(rf"/page/libraries/{re.escape(library_id)}$"), timeout=_step_ms())
            page.get_by_label("问题", exact=True).fill(QUESTION)
            page.get_by_role("button", name="提问", exact=True).click(no_wait_after=True)
            try:
                page.wait_for_url(
                    re.compile(rf"/page/libraries/{re.escape(library_id)}/ask$"),
                    timeout=target.ask_timeout_s * 1000,
                )
            except PlaywrightTimeoutError as error:
                state = _ask_timeout_state(page, verifier, library_id)
                raise AssertionError(f"提问等待超时（{target.ask_timeout_s} 秒）：{state}") from error
            page.wait_for_selector("section.ask-result", timeout=_step_ms())
            assert page.locator(".question").inner_text() == f"问题：{QUESTION}"
            assert page.locator(".answer-status").inner_text() == "有原文依据"
            ask_run_id = run_id_in_page(page)
            ask_run = verifier.run(ask_run_id)
            ask_references = check_ask_run(ask_run, library_id=library_id, question=QUESTION)
            answer = ask_run.get("answer") or ""
            page_answer = page.locator(".answer").inner_text()
            check_page_answer(answer, page_answer, ask_references)

            for ref in ask_references:
                label = f"出处 {ref.get('evidence_id')}"
                check_reference_identity(
                    ref,
                    library_id=library_id,
                    source_id=source["id"],
                    source_path=source_path,
                    label=label,
                )
                lines = verifier.source_lines(library_id, source["id"], ref["start_line"], ref["end_line"])
                check_reference_lines(ref, lines, label=label)
                cited_by = check_cited_by(ref, new_article_paths=new_article_paths, label=label)
                for item in cited_by:
                    cited_filename = item["path"].rsplit("/", 1)[-1]
                    cited = verifier.get_json(f"/v1/libraries/{library_id}/wiki/{cited_filename}")
                    assert cited["path"] == item["path"]
                    assert any(
                        check.get("key") == item.get("key") and check.get("path") == source_path
                        for check in cited["checks"]
                    )

            page_references = page.locator("ul.references li.reference")
            assert page_references.count() == len(ask_references)
            texts = [
                page.locator("ul.references li.reference pre.reference-text").nth(index).text_content()
                for index in range(len(ask_references))
            ]
            assert texts == [ref["text"] for ref in ask_references]
            links = page.locator("ul.references li.reference a")
            assert links.count() == len(ask_references)
            for index, ref in enumerate(ask_references):
                href = links.nth(index).get_attribute("href") or ""
                parts = urlsplit(resolve_link(target.base_url, href))
                assert parts.path == f"/page/libraries/{library_id}/view"
                query = parse_qs(parts.query)
                assert query.get("path") == [ref["path"]]
                assert query.get("start") == [str(ref["start_line"])]
                assert query.get("end") == [str(ref["end_line"])]
                if ref.get("file_line_start") is not None:
                    assert parts.fragment == f"L{ref['file_line_start']}"
            stock_marker = fact_marker(answer, "stock")
            assert stock_marker is not None, "答案里的库存结论没有标出处编号"
            clicked_index = next(
                (index for index, ref in enumerate(ask_references) if ref.get("evidence_id") == stock_marker),
                None,
            )
            assert clicked_index is not None, f"库存结论的出处 {stock_marker} 不在出处列表里"
            clicked_ref = ask_references[clicked_index]
            assert "stock" in supported_facts(clicked_ref.get("text") or ""), "点的出处不支持库存结论"

        with ledger.step(STEPS[6]):
            page.locator("ul.references li.reference a").nth(clicked_index).click()
            page.wait_for_selector("div.source-line.highlight", timeout=_step_ms())
            parts = urlsplit(page.url)
            assert parts.path == f"/page/libraries/{library_id}/view"
            query = parse_qs(parts.query)
            assert query.get("path") == [clicked_ref["path"]]
            assert query.get("start") == [str(clicked_ref["start_line"])]
            assert query.get("end") == [str(clicked_ref["end_line"])]
            if clicked_ref.get("file_line_start") is not None:
                assert parts.fragment == f"L{clicked_ref['file_line_start']}"
            expected_count = clicked_ref["end_line"] - clicked_ref["start_line"] + 1
            highlighted = page.locator("div.source-line.highlight")
            assert highlighted.count() == expected_count
            shown_texts = [
                highlighted.nth(index).locator(".line-text").text_content() for index in range(expected_count)
            ]
            shown_numbers = [
                int(highlighted.nth(index).locator(".line-no").text_content())
                for index in range(expected_count)
            ]
            read = verifier.source_lines(
                library_id,
                clicked_ref["source_id"],
                clicked_ref["start_line"],
                clicked_ref["end_line"],
            )
            assert read["path"] == clicked_ref["path"] == source_path
            check_reference_lines(clicked_ref, read, label="点开的出处")
            assert shown_texts == [line["text"] for line in read["lines"]]
            assert shown_numbers == [line["file_line"] for line in read["lines"]]
            assert "\n".join(shown_texts) == clicked_ref["text"]
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        report = ledger.report()
        artifacts = session.save_failure_artifacts(report)
        raise AssertionError(
            f"{type(error).__name__}: {error}\n\n{report}\n截图与跟踪（本机临时目录）：{artifacts}"
        ) from error
