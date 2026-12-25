"""The home dialog on a live isolated service (issue #360).

One dialog asks one or two personal libraries or one knowledge network. This scenario runs only
when ``LORE_E2E_LIVE=1`` and ``LORE_E2E_BASE_URL`` names a loopback service (see e2e/README.md);
otherwise the tests skip. It creates its own uniquely named libraries, uploads the synthetic
fixture, compiles, asks through the home page, reads the backend back without a cookie and clicks
a reference down to the highlighted source lines. The knowledge-network scenario skips itself
when the service was started without a network database or LightRAG.
"""

from __future__ import annotations

import re
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from e2e.support import (
    QUESTION,
    SOURCE_FILE,
    STEP_TIMEOUT_S,
    StepLedger,
    check_answer_facts,
    check_ask_run,
    check_page_answer,
    check_reference_identity,
    library_id_from_url,
    query_of,
    resolve_link,
    run_id_in_page,
)

pytestmark = pytest.mark.e2e

STEPS = (
    "1. 建两个库、上传并编译",
    "2. @ 选一个库并点出处",
    "3. @ 选两个库",
    "4. 自然语言选库",
    "5. 意图不清时让用户选择",
    "6. 串库与多知识网被拒绝",
)


def _ms():
    return STEP_TIMEOUT_S * 1000


def _home(page, target):
    page.goto(target.base_url, wait_until="load")
    page.wait_for_url(re.compile(r"/page/libraries$"), timeout=_ms())


def _create_library(page, target, name, title):
    _home(page, target)
    page.get_by_label("名字").fill(name)
    page.get_by_label("标题").fill(title)
    page.get_by_role("button", name="新建库", exact=True).click()
    page.wait_for_url(re.compile(r"/page/libraries/[0-9a-fA-F-]{36}$"), timeout=_ms())
    library_id = library_id_from_url(page.url)
    assert page.get_by_role("heading", name=title, exact=True).is_visible()
    record = target.verifier.get_json(f"/v1/libraries/{library_id}")
    assert record["name"] == name and record["title"] == title
    return library_id


def _upload_and_compile(page, target, library_id):
    base = f"{target.base_url}/page/libraries/{library_id}"
    page.goto(base, wait_until="load")
    page.locator('input[type="file"]').set_input_files(str(SOURCE_FILE))
    page.get_by_role("button", name="上传", exact=True).click()
    page.wait_for_url(re.compile(rf"/page/libraries/{re.escape(library_id)}/view\?"), timeout=_ms())
    source_path = query_of(page.url).get("path", [None])[0]
    assert source_path and source_path.startswith("raw/articles/")
    items = target.verifier.get_json(f"/v1/libraries/{library_id}/sources")["items"]
    assert len(items) == 1
    source = items[0]
    assert source["path"] == source_path
    page.goto(base, wait_until="load")
    page.get_by_role("button", name="编译", exact=True).click(no_wait_after=True)
    try:
        page.wait_for_url(
            re.compile(rf"/page/libraries/{re.escape(library_id)}/compile$"),
            timeout=target.compile_timeout_s * 1000,
        )
    except PlaywrightTimeoutError as error:
        state = target.verifier.get_json(f"/v1/libraries/{library_id}")
        raise AssertionError(
            f"编译等待超时（{target.compile_timeout_s} 秒）：库 revision {state.get('revision')}"
        ) from error
    page.wait_for_selector("section.compile-result", timeout=_ms())
    assert page.locator(".compile-status").inner_text() == "状态：completed"
    assert page.locator(".compile-refused").inner_text() == "没通过 0 篇"
    return source


def _ask_home(page, target, message):
    _home(page, target)
    page.locator("#home-message").fill(message)
    page.get_by_role("button", name="提问", exact=True).click(no_wait_after=True)
    try:
        page.wait_for_url(re.compile(r"/page/ask$"), timeout=target.ask_timeout_s * 1000)
    except PlaywrightTimeoutError as error:
        state = (
            f"页面地址 {page.url}，回答区 {page.locator('section.home-answer').count()} 个，"
            f"错误页 {page.locator('section.error').count()} 个"
        )
        raise AssertionError(f"首页提问等待超时（{target.ask_timeout_s} 秒）：{state}") from error


def _check_layout(page):
    question = page.locator(".chat-question")
    answer = page.locator(".chat-answer")
    assert question.is_visible() and answer.is_visible()
    q_box = question.bounding_box()
    a_box = answer.bounding_box()
    assert q_box and a_box
    assert q_box["x"] > a_box["x"], f"问题没有靠右：问题 {q_box}，回答 {a_box}"
    assert q_box["x"] + q_box["width"] / 2 > a_box["x"] + a_box["width"] / 2


def _click_reference(page, target, *, library_id, source, index=0):
    reference = page.locator("ul.references li.reference").nth(index)
    assert reference.is_visible(), "回答没有列出出处"
    link = reference.locator("a").first
    href = link.get_attribute("href") or ""
    parts = urlsplit(resolve_link(target.base_url, href))
    assert parts.path == f"/page/libraries/{library_id}/view"
    query = parse_qs(parts.query)
    assert query.get("path") == [source["path"]]
    start = int(query["start"][0])
    end = int(query["end"][0])
    expected_text = reference.locator("pre.reference-text").text_content()
    read = target.verifier.source_lines(library_id, source["id"], start, end)
    assert expected_text == "\n".join(line["text"] for line in read["lines"])
    link.click()
    page.wait_for_selector("div.source-line.highlight", timeout=_ms())
    current = urlsplit(page.url)
    assert current.path == f"/page/libraries/{library_id}/view"
    assert parse_qs(current.query).get("path") == [source["path"]]
    assert current.fragment == f"L{read['lines'][0]['file_line']}"
    shown = [
        page.locator("div.source-line.highlight").nth(position).locator(".line-text").text_content()
        for position in range(len(read["lines"]))
    ]
    assert shown == [line["text"] for line in read["lines"]]
    shown_numbers = [
        int(page.locator("div.source-line.highlight").nth(position).locator(".line-no").text_content())
        for position in range(len(read["lines"]))
    ]
    assert shown_numbers == [line["file_line"] for line in read["lines"]]
    return read


def _single_library_check(run, *, library_id, source, question):
    references = check_ask_run(run, library_id=library_id, question=question)
    assert references
    for reference in references:
        check_reference_identity(
            reference,
            library_id=library_id,
            source_id=source["id"],
            source_path=source["path"],
            label="首页出处",
        )
        assert isinstance(reference.get("start_line"), int) and isinstance(reference.get("end_line"), int)
    return references


def test_home_dialog_selects_libraries_by_at_or_name_and_asks_the_user_when_unclear(target, session):
    page = session.page
    verifier = target.verifier
    ledger = StepLedger(STEPS)
    token = uuid.uuid4().hex[:8]
    firstName, firstTitle = f"home-a-{token}", f"首页测试甲 {token}"
    secondName, secondTitle = f"home-b-{token}", f"首页测试乙 {token}"

    try:
        with ledger.step(STEPS[0]):
            first_id = _create_library(page, target, firstName, firstTitle)
            second_id = _create_library(page, target, secondName, secondTitle)
            first_source = _upload_and_compile(page, target, first_id)
            second_source = _upload_and_compile(page, target, second_id)

        with ledger.step(STEPS[1]):
            _ask_home(page, target, f'@"{firstTitle}" {QUESTION}')
            page.wait_for_selector("section.home-answer", timeout=_ms())
            assert f"已选范围：个人库 {firstTitle}" in page.locator(".selected-scope").inner_text()
            assert page.locator(".chat-question .question").inner_text() == f"问题：{QUESTION}"
            assert page.locator(".chat-answer .answer-status").inner_text() == "有原文依据"
            _check_layout(page)
            run = verifier.run(run_id_in_page(page))
            references = _single_library_check(
                run, library_id=first_id, source=first_source, question=QUESTION
            )
            check_page_answer(
                run.get("answer") or "",
                page.locator(".chat-answer .answer").inner_text(),
                references,
            )
            _click_reference(page, target, library_id=first_id, source=first_source)
            assert SOURCE_FILE.name not in page.locator("section.error").all_inner_texts()

        with ledger.step(STEPS[2]):
            _ask_home(page, target, f'@"{firstTitle}" @"{secondTitle}" {QUESTION}')
            page.wait_for_selector("section.home-answer", timeout=_ms())
            scope = page.locator(".selected-scope").inner_text()
            assert firstTitle in scope and secondTitle in scope and "个人库" in scope
            _check_layout(page)
            run = verifier.run(run_id_in_page(page))
            assert run.get("question") == QUESTION and run.get("kind") == "ask"
            assert run.get("grounding_status") == "grounded", run
            check_answer_facts(run.get("answer") or "", label="两库后端答案")
            check_answer_facts(page.locator(".chat-answer .answer").inner_text(), label="两库页面答案")
            retrieval = run.get("retrieval") or {}
            wiki_ids = {
                str(verifier.get_json(f"/v1/libraries/{library_id}")["id"])
                for library_id in (first_id, second_id)
            }
            retrieval_libraries = [entry.get("library_id") for entry in retrieval.get("libraries") or []]
            assert len(retrieval_libraries) == 2, retrieval_libraries
            assert set(retrieval_libraries) <= wiki_ids
            by_library = {first_id: first_source, second_id: second_source}
            references = run.get("references") or []
            assert references, "两库回答没有出处"
            for reference in references:
                library_id = reference.get("library_id")
                assert library_id in by_library, f"两库回答串库：{library_id!r}"
                check_reference_identity(
                    reference,
                    library_id=library_id,
                    source_id=by_library[library_id]["id"],
                    source_path=by_library[library_id]["path"],
                    label="两库出处",
                )
            first_ref = references[0]
            _click_reference(
                page,
                target,
                library_id=first_ref["library_id"],
                source=by_library[first_ref["library_id"]],
            )

        with ledger.step(STEPS[3]):
            natural = f"在 {firstTitle} 里问 {QUESTION}"
            _ask_home(page, target, natural)
            page.wait_for_selector("section.home-answer", timeout=_ms())
            assert f"已选范围：个人库 {firstTitle}" in page.locator(".selected-scope").inner_text()
            _check_layout(page)
            run = verifier.run(run_id_in_page(page))
            _single_library_check(run, library_id=first_id, source=first_source, question=natural)

        with ledger.step(STEPS[4]):
            _ask_home(page, target, QUESTION)
            page.wait_for_selector("section.scope-chooser", timeout=_ms())
            assert page.locator("section.home-answer").count() == 0
            choices = page.locator("section.scope-chooser button")
            labels = [choices.nth(index).inner_text() for index in range(choices.count())]
            assert any(firstTitle in label for label in labels)
            assert any(secondTitle in label for label in labels)
            page.get_by_role("button", name=re.compile(re.escape(firstTitle))).click()
            page.wait_for_selector("section.home-answer", timeout=_ms())
            assert f"已选范围：个人库 {firstTitle}" in page.locator(".selected-scope").inner_text()
            _check_layout(page)
            run = verifier.run(run_id_in_page(page))
            _single_library_check(run, library_id=first_id, source=first_source, question=QUESTION)

        with ledger.step(STEPS[5]):
            _ask_home(page, target, f'@"{firstTitle}" #some-network {QUESTION}')
            page.wait_for_selector("section.error", timeout=_ms())
            assert page.locator(".error-kind").inner_text() == "错误种类：scope-mixed"
            assert page.locator("section.home-answer").count() == 0
            _ask_home(page, target, f"#net-one #net-two {QUESTION}")
            page.wait_for_selector("section.scope-chooser", timeout=_ms())
            chooser_text = page.locator("section.scope-chooser").inner_text()
            assert "没有找到知识网" in chooser_text
            assert "#net-one" in chooser_text and "#net-two" in chooser_text
            assert page.locator("section.home-answer").count() == 0
            assert page.locator(".run-id").count() == 0
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        report = ledger.report()
        artifacts = session.save_failure_artifacts(report)
        raise AssertionError(
            f"{type(error).__name__}: {error}\n\n{report}\n截图与跟踪（本机临时目录）：{artifacts}"
        ) from error


def test_home_dialog_asks_one_knowledge_network_on_a_configured_service(target, session):
    page = session.page
    verifier = target.verifier
    try:
        response = page.goto(f"{target.base_url}/page/networks", wait_until="load")
    except PlaywrightError as error:
        pytest.fail(f"访问知识网页失败（连接异常）：{error}")
    status = response.status if response is not None else None
    if (
        status != 200
        or page.locator("section.error").count()
        or "知识网" not in page.locator("main").inner_text()
    ):
        pytest.skip(f"隔离服务没有可用的知识网页面（HTTP {status}），网络检索场景未到达")
    token = uuid.uuid4().hex[:8]
    name, title = f"net-lib-{token}", f"网络库 {token}"
    network_name = f"home net {token}"
    library_id = _create_library(page, target, name, title)
    source = _upload_and_compile(page, target, library_id)

    page.goto(f"{target.base_url}/page/networks", wait_until="load")
    page.get_by_label("名字").fill(network_name)
    page.get_by_role("button", name="新建知识网", exact=True).click()
    try:
        page.wait_for_url(re.compile(r"/page/networks/[0-9a-fA-F-]{36}$"), timeout=_ms())
    except PlaywrightTimeoutError as error:
        raise AssertionError(
            f"新建知识网失败：页面地址 {page.url}，错误页 {page.locator('section.error').count()} 个"
        ) from error
    network_id = page.url.rsplit("/", 1)[-1]
    page.get_by_label("个人库").select_option(library_id)
    page.get_by_role("button", name="加入知识网", exact=True).click()
    try:
        page.wait_for_selector("text=已批准 1 篇", timeout=_ms())
    except PlaywrightTimeoutError as error:
        text = page.locator("body").inner_text()
        if "LightRAG 未配置" in text or page.locator("section.error").count():
            pytest.skip("隔离服务没有配置 LightRAG 或网络数据库异常，网络检索场景未到达")
        raise AssertionError(f"加入知识网后没有显示已批准：{text[:200]}") from error
    assert page.url == f"{target.base_url}/page/networks/{network_id}"
    main_text = page.locator("main").inner_text()
    if (
        page.locator("section.error").count()
        or "LightRAG 未配置" in main_text
        or page.locator(".index-error").count()
    ):
        pytest.skip("隔离服务没有配置 LightRAG 或网络数据库异常，网络检索场景未到达")
    assert title in main_text
    rebuild = page.get_by_role("button", name="重建 / 更新索引", exact=True)
    if rebuild.count() == 0:
        pytest.skip("知识网管理页没有重建入口（LightRAG 不可用），网络检索场景未到达")
    with page.expect_navigation(timeout=target.compile_timeout_s * 1000):
        rebuild.click(no_wait_after=True)
    page.wait_for_selector("text=索引已就绪", timeout=_ms())
    assert page.url == f"{target.base_url}/page/networks/{network_id}"

    _ask_home(page, target, f'#"{network_name}" {QUESTION}')
    page.wait_for_selector("section.home-answer", timeout=_ms())
    assert f"已选范围：知识网 {network_name}" in page.locator(".selected-scope").inner_text()
    assert page.locator(".chat-question .question").inner_text() == f"问题：{QUESTION}"
    assert page.locator(".chat-answer .answer-status").inner_text() == "有原文依据"
    _check_layout(page)
    page_answer = page.locator(".chat-answer .answer").inner_text()
    check_answer_facts(page_answer, label="知识网页面答案")
    reference = page.locator("ul.references li.reference").first
    assert reference.is_visible(), "知识网回答没有出处"
    shown = reference.locator("pre.reference-text").text_content()
    link = reference.locator("a").first
    parts = urlsplit(resolve_link(target.base_url, link.get_attribute("href") or ""))
    assert parts.path == f"/page/libraries/{library_id}/view"
    query = parse_qs(parts.query)
    assert query.get("path") == [source["path"]]
    start, end = int(query["start"][0]), int(query["end"][0])
    read = verifier.source_lines(library_id, source["id"], start, end)
    assert shown == "\n".join(line["text"] for line in read["lines"])
    link.click()
    page.wait_for_selector("div.source-line.highlight", timeout=_ms())
    shown_lines = [
        page.locator("div.source-line.highlight").nth(position).locator(".line-text").text_content()
        for position in range(len(read["lines"]))
    ]
    assert shown_lines == [line["text"] for line in read["lines"]]

    natural = f"在 {network_name} 里问 {QUESTION}"
    _ask_home(page, target, natural)
    page.wait_for_selector("section.home-answer", timeout=_ms())
    assert f"已选范围：知识网 {network_name}" in page.locator(".selected-scope").inner_text()
    assert page.locator(".chat-question .question").inner_text() == f"问题：{natural}"
    assert page.locator(".chat-answer .answer-status").inner_text() == "有原文依据"
    _check_layout(page)
    check_answer_facts(page.locator(".chat-answer .answer").inner_text(), label="知识网自然语言答案")
    assert page.locator("ul.references li.reference").count() >= 1

    # Two existing networks are refused; an unknown network name is not treated as a scope.
    second_name = f"other net {token}"
    page.goto(f"{target.base_url}/page/networks", wait_until="load")
    page.get_by_label("名字").fill(second_name)
    page.get_by_role("button", name="新建知识网", exact=True).click()
    page.wait_for_url(re.compile(r"/page/networks/[0-9a-fA-F-]{36}$"), timeout=_ms())
    assert second_name in page.locator("main").inner_text()
    _ask_home(page, target, f'#"{network_name}" #"{second_name}" {QUESTION}')
    page.wait_for_selector("section.error", timeout=_ms())
    assert page.locator(".error-kind").inner_text() == "错误种类：scope-too-many-networks"
    assert page.locator("section.home-answer").count() == 0
    assert page.locator(".run-id").count() == 0
    unknown = f"no-such-{token}"
    _ask_home(page, target, f"#{unknown} {QUESTION}")
    page.wait_for_selector("section.scope-chooser", timeout=_ms())
    chooser_text = page.locator("section.scope-chooser").inner_text()
    assert "没有找到知识网" in chooser_text and f"#{unknown}" in chooser_text
    assert page.locator("section.home-answer").count() == 0
    assert page.locator(".run-id").count() == 0
