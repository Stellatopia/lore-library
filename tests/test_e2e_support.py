"""Resolving page links for the browser scenario uses the configured target host."""

from __future__ import annotations

import copy

import pytest

from e2e.support import (
    QUESTION,
    SEARCH_WORD,
    IsolationError,
    body_lines,
    check_answer_evidence,
    check_answer_facts,
    check_ask_run,
    check_cited_by,
    check_index_status,
    check_page_answer,
    check_reference_identity,
    check_reference_lines,
    fact_marker,
    new_wiki_hits,
    resolve_link,
    supported_facts,
    validate_base_url,
)

BASE_URL = "http://127.0.0.1:8765"


def test_a_relative_link_uses_the_configured_host():
    href = "/page/libraries/lib-1/view?path=raw/articles/a.md&start=2&end=3#L7"

    resolved = resolve_link(BASE_URL, href)

    assert resolved == f"{BASE_URL}{href}"


def test_a_link_cannot_be_resolved_without_a_configured_host():
    with pytest.raises(IsolationError, match="LORE_E2E_BASE_URL"):
        resolve_link("", "/page/libraries/lib-1/view")


def test_an_unset_target_address_is_refused_before_use():
    with pytest.raises(IsolationError, match="LORE_E2E_BASE_URL"):
        validate_base_url("")


# -- the synthetic sample of #252: good values pass, wrong facts and wrong evidence fail ---------

LIBRARY_ID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
OTHER_LIBRARY_ID = "9c858901-8a57-4791-81fe-4c455b099bc9"
SOURCE_ID = "a" * 64
SOURCE_SHA = "b" * 64
SOURCE_PATH = "raw/articles/2032-04-18-zheron252q-stock.md"
ARTICLE_PATH = "wiki/references/zheron252q-stock.md"
SOURCE_TEXT = "# 测试仓库存量记录\n\nzheron252q 的库存是 37 罐。\n\n盘点日期是 2032-04-18，库房代号是 b7。\n"
GOOD_ANSWER = "zheron252q 的库存是 37 罐 [E1]；盘点日期是 2032-04-18，库房代号是 b7 [E2]。"
DATED_ANSWER = "2026-12-25：" + GOOD_ANSWER
REPORTED_DATED_ANSWER = (
    "2026-12-25：zheron252q 的库存是 37 罐 [E1]，盘点日期是 2032-04-18，"
    "库房代号是 b7 [E2]。来源状态均为现行 [E1][E2]。"
)
PERIOD_DATED_ANSWER = (
    "2026-12-25。zheron252q 的库存是 37 罐 [E1]，盘点日期是 2032-04-18，"
    "库房代号是 b7 [E2]。来源状态均为现行 [E1][E2]。"
)


def source_read(start_line, end_line):
    body = body_lines(SOURCE_TEXT)
    return {
        "source_id": SOURCE_ID,
        "path": SOURCE_PATH,
        "start_line": start_line,
        "end_line": end_line,
        "content_sha256": SOURCE_SHA,
        "lines": [
            {"line": number, "file_line": number + 10, "text": body[number - 1], "page": None}
            for number in range(start_line, end_line + 1)
        ],
    }


def reference(
    evidence_id,
    start_line,
    end_line,
    *,
    library_id=LIBRARY_ID,
    text=None,
    source_id=SOURCE_ID,
    path=SOURCE_PATH,
):
    read = source_read(start_line, end_line)
    return {
        "evidence_id": evidence_id,
        "library_id": library_id,
        "source_id": source_id,
        "path": path,
        "status": "current",
        "start_line": start_line,
        "end_line": end_line,
        "file_line_start": read["lines"][0]["file_line"],
        "text": "\n".join(line["text"] for line in read["lines"]) if text is None else text,
        "content_sha256": SOURCE_SHA,
        "cited_by": [{"path": ARTICLE_PATH, "key": "k1"}],
    }


def good_references():
    return [reference("E1", 3, 3), reference("E2", 5, 5)]


def ask_run(*, references=None, **changes):
    run = {
        "kind": "ask",
        "library_id": LIBRARY_ID,
        "question": QUESTION,
        "run_ok": True,
        "grounding_status": "grounded",
        "evidence_layer": "wiki",
        "answer": GOOD_ANSWER,
        "references": good_references() if references is None else copy.deepcopy(references),
        "articles": [],
        "retrieval": {"libraries": [{"library_id": LIBRARY_ID, "wiki": {"hits": 1}}]},
    }
    run.update(changes)
    return run


def search_run(
    *,
    hit_library_id=LIBRARY_ID,
    layer="wiki",
    filename=ARTICLE_PATH,
    mapping_status="mapped",
    references=None,
    **changes,
):
    refs = good_references() if references is None else copy.deepcopy(references)
    for ref in refs:
        ref.pop("evidence_id", None)
    hit = {
        "layer": layer,
        "library_id": hit_library_id,
        "title": "测试仓库存量记录",
        "document": {"filename": filename, "start_line": 3, "end_line": 5},
        "mapping_status": mapping_status,
        "source_refs": refs,
    }
    run = {
        "kind": "search",
        "library_id": LIBRARY_ID,
        "query": SEARCH_WORD,
        "engine": "qmd",
        "mode": "bm25",
        "qmd_unavailable": False,
        "fallback": False,
        "retrieval": {"libraries": [{"library_id": LIBRARY_ID}]},
        "hits": [hit],
    }
    run.update(changes)
    return run


def index_status(**changes):
    status = {
        "engine": "qmd",
        "mode": "bm25",
        "collections": {"wiki": f"lib-{LIBRARY_ID}", "raw": f"raw-{LIBRARY_ID}"},
        "wiki_files": 6,
        "raw_files": 6,
        "dirty": False,
        "current": True,
        "qmd_available": True,
        "built": True,
        "last_updated_at": "2026-12-24T00:00:00Z",
        "health": "available",
    }
    status.update(changes)
    return status


def test_the_synthetic_sample_asks_for_and_states_all_three_facts():
    assert "库存" in QUESTION and "罐" in QUESTION
    assert "盘点日期" in QUESTION and "库房" in QUESTION
    check_answer_facts(GOOD_ANSWER)
    assert supported_facts(GOOD_ANSWER) == {"stock", "date", "warehouse"}
    assert fact_marker(GOOD_ANSWER, "stock") == "E1"
    assert fact_marker(GOOD_ANSWER, "date") == "E2"
    assert fact_marker(GOOD_ANSWER, "warehouse") == "E2"
    check_page_answer(GOOD_ANSWER, GOOD_ANSWER, good_references())


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(GOOD_ANSWER.replace("37 罐", "137 罐"), id="137"),
        pytest.param(GOOD_ANSWER.replace("37 罐", "37 瓶"), id="wrong-unit"),
        pytest.param(GOOD_ANSWER.replace("2032-04-18", "2032-04-19"), id="wrong-date"),
        pytest.param(GOOD_ANSWER.replace("b7", "b8"), id="wrong-warehouse"),
    ],
)
def test_a_wrong_answer_fact_is_refused_on_the_backend_and_the_page(answer):
    with pytest.raises(AssertionError):
        check_answer_facts(answer)
    with pytest.raises(AssertionError):
        check_page_answer(answer, GOOD_ANSWER, good_references())
    with pytest.raises(AssertionError):
        check_page_answer(GOOD_ANSWER, answer, good_references())
    assert "stock" not in supported_facts("库存是 137 罐。")
    assert supported_facts("库存是 137 罐。") == set()


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("2026-12-25：", id="fullwidth-colon"),
        pytest.param("2026-12-25:", id="ascii-colon"),
        pytest.param("  2026-12-25：", id="leading-spaces"),
        pytest.param("\n2026-12-25:", id="leading-newline"),
    ],
)
def test_an_answer_date_prefix_passes_with_the_body_stocktake_date(prefix):
    answer = prefix + GOOD_ANSWER
    check_answer_facts(answer)
    assert supported_facts(answer) == {"stock", "date", "warehouse"}
    assert fact_marker(answer, "stock") == "E1"
    assert fact_marker(answer, "date") == "E2"
    assert fact_marker(answer, "warehouse") == "E2"
    check_page_answer(answer, answer, good_references())
    check_page_answer(answer, GOOD_ANSWER, good_references())


def test_the_reported_answer_with_a_date_prefix_passes_and_keeps_its_fact_markers():
    check_answer_facts(REPORTED_DATED_ANSWER)
    assert supported_facts(REPORTED_DATED_ANSWER) == {"stock", "date", "warehouse"}
    assert fact_marker(REPORTED_DATED_ANSWER, "stock") == "E1"
    assert fact_marker(REPORTED_DATED_ANSWER, "date") == "E2"
    assert fact_marker(REPORTED_DATED_ANSWER, "warehouse") == "E2"
    check_page_answer(REPORTED_DATED_ANSWER, REPORTED_DATED_ANSWER, good_references())


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("2026-12-25。", id="period"),
        pytest.param("  2026-12-25。", id="leading-spaces-period"),
        pytest.param("\n2026-12-25。", id="leading-newline-period"),
    ],
)
def test_a_period_terminated_answer_date_prefix_passes_with_the_body_stocktake_date(prefix):
    answer = prefix + GOOD_ANSWER
    check_answer_facts(answer)
    assert supported_facts(answer) == {"stock", "date", "warehouse"}
    assert fact_marker(answer, "stock") == "E1"
    assert fact_marker(answer, "date") == "E2"
    assert fact_marker(answer, "warehouse") == "E2"
    check_page_answer(answer, answer, good_references())
    check_page_answer(answer, GOOD_ANSWER, good_references())


def test_the_period_prefixed_answer_passes_and_keeps_its_fact_markers():
    check_answer_facts(PERIOD_DATED_ANSWER)
    assert supported_facts(PERIOD_DATED_ANSWER) == {"stock", "date", "warehouse"}
    assert fact_marker(PERIOD_DATED_ANSWER, "stock") == "E1"
    assert fact_marker(PERIOD_DATED_ANSWER, "date") == "E2"
    assert fact_marker(PERIOD_DATED_ANSWER, "warehouse") == "E2"
    check_page_answer(PERIOD_DATED_ANSWER, PERIOD_DATED_ANSWER, good_references())


def test_a_stocktake_fact_at_the_start_of_the_body_is_not_an_answer_date_prefix():
    answer = "2032-04-18 盘点，库房代号是 b7 [E2]。zheron252q 的库存是 37 罐 [E1]。"
    check_answer_facts(answer)
    assert supported_facts(answer) == {"stock", "date", "warehouse"}
    assert fact_marker(answer, "stock") == "E1"
    assert fact_marker(answer, "date") == "E2"
    assert fact_marker(answer, "warehouse") == "E2"
    check_page_answer(answer, answer, good_references())


def test_a_date_prefix_alone_does_not_count_as_the_stocktake_date():
    answer = "2026-12-25：zheron252q 的库存是 37 罐 [E1]，库房代号是 b7 [E2]。"
    assert supported_facts("2026-12-25：") == set()
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_answer_facts(answer)
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_page_answer(answer, GOOD_ANSWER, good_references())
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_page_answer(GOOD_ANSWER, answer, good_references())


def test_a_prefix_with_the_expected_date_is_still_only_a_timestamp():
    answer = "2032-04-18：zheron252q 的库存是 37 罐 [E1]，库房代号是 b7 [E2]。"
    assert supported_facts(answer) == {"stock", "warehouse"}
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_answer_facts(answer)
    dated = "2032-04-18：" + GOOD_ANSWER
    check_answer_facts(dated)
    assert fact_marker(dated, "date") == "E2"


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(DATED_ANSWER.replace("2032-04-18", "2032-04-19"), id="wrong-body-date"),
        pytest.param(DATED_ANSWER + "复核日期 2032-04-19。", id="extra-wrong-date"),
        pytest.param(DATED_ANSWER + "复核日期 2032-04-19，再次确认 2032-04-19。", id="duplicate-wrong-date"),
        pytest.param("2026-12-25 " + GOOD_ANSWER, id="start-date-without-colon"),
        pytest.param("盘点记录 2026-12-25：" + GOOD_ANSWER, id="date-colon-outside-start"),
    ],
)
def test_a_date_prefix_does_not_allow_a_wrong_stocktake_date(answer):
    with pytest.raises(AssertionError, match="盘点日期不对"):
        check_answer_facts(answer)
    with pytest.raises(AssertionError, match="盘点日期不对"):
        check_page_answer(answer, GOOD_ANSWER, good_references())
    with pytest.raises(AssertionError, match="盘点日期不对"):
        check_page_answer(GOOD_ANSWER, answer, good_references())


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(
            "2026-12-25。zheron252q 的库存是 37 罐 [E1]，库房代号是 b7 [E2]。",
            id="period-prefix-only",
        ),
        pytest.param(
            "2032-04-18。zheron252q 的库存是 37 罐 [E1]，库房代号是 b7 [E2]。",
            id="period-prefix-with-expected-date-only",
        ),
        pytest.param(
            "  2026-12-25。zheron252q 的库存是 37 罐 [E1]，库房代号是 b7 [E2]。",
            id="leading-spaces-period-prefix-only",
        ),
    ],
)
def test_a_period_answer_date_prefix_alone_does_not_count_as_the_stocktake_date(answer):
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_answer_facts(answer)
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_page_answer(answer, GOOD_ANSWER, good_references())
    with pytest.raises(AssertionError, match="没有写明盘点日期"):
        check_page_answer(GOOD_ANSWER, answer, good_references())


def test_a_period_date_prefix_alone_supports_no_stocktake_date_fact():
    assert supported_facts("2026-12-25。") == set()
    assert supported_facts("2032-04-18。") == set()


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(PERIOD_DATED_ANSWER.replace("37 罐", "137 罐"), id="137"),
        pytest.param(PERIOD_DATED_ANSWER.replace("37 罐", "37 瓶"), id="wrong-unit"),
        pytest.param(PERIOD_DATED_ANSWER.replace("2032-04-18", "2032-04-19"), id="wrong-date"),
        pytest.param(PERIOD_DATED_ANSWER.replace("b7", "b8"), id="wrong-warehouse"),
        pytest.param(PERIOD_DATED_ANSWER + "复核日期 2032-04-19。", id="extra-wrong-date"),
        pytest.param(
            PERIOD_DATED_ANSWER.replace("2032-04-18", "2032-04-18，复核 2032-04-19"),
            id="right-and-wrong-date",
        ),
        pytest.param("盘点记录 2026-12-25：" + GOOD_ANSWER, id="colon-date-prefix-inside-body"),
        pytest.param("盘点记录 2026-12-25。" + GOOD_ANSWER, id="period-date-prefix-inside-body"),
        pytest.param("2026-12-25 " + GOOD_ANSWER, id="periodless-date-prefix"),
    ],
)
def test_a_period_prefixed_answer_still_refuses_any_wrong_fact_or_stray_date(answer):
    with pytest.raises(AssertionError):
        check_answer_facts(answer)
    with pytest.raises(AssertionError):
        check_page_answer(answer, GOOD_ANSWER, good_references())
    with pytest.raises(AssertionError):
        check_page_answer(GOOD_ANSWER, answer, good_references())


def test_a_title_only_reference_is_refused_even_when_it_is_the_source_heading():
    heading = body_lines(SOURCE_TEXT)[0]
    title_only = [reference("E1", 1, 1), reference("E2", 1, 1)]
    for ref in title_only:
        ref["text"] = heading
    with pytest.raises(AssertionError, match="没有支持"):
        check_answer_evidence(GOOD_ANSWER, title_only)
    empty = good_references()
    for ref in empty:
        ref["text"] = ""
    with pytest.raises(AssertionError, match="没有支持"):
        check_answer_evidence(GOOD_ANSWER, empty)


def test_a_fact_must_cite_the_reference_that_states_it():
    swapped = [reference("E1", 5, 5), reference("E2", 3, 3)]
    with pytest.raises(AssertionError, match="不支持"):
        check_answer_evidence(GOOD_ANSWER, swapped)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"text": "# 测试仓库存量记录"}, id="heading-only"),
        pytest.param({"file_line_start": 99}, id="file-line"),
        pytest.param({"content_sha256": "c" * 64}, id="content-sha"),
        pytest.param({"start_line": 4}, id="line-range"),
        pytest.param({"source_id": "d" * 64}, id="source-id"),
        pytest.param({"path": "raw/articles/other.md"}, id="path"),
    ],
)
def test_reference_lines_must_match_the_backend_read(change):
    ref = reference("E1", 3, 3)
    ref.update(change)
    with pytest.raises(AssertionError):
        check_reference_lines(ref, source_read(3, 3))
    read = source_read(3, 3)
    read["lines"][0]["text"] = "zheron252q 的库存是 137 罐。"
    with pytest.raises(AssertionError):
        check_reference_lines(reference("E1", 3, 3), read)


def test_evidence_must_be_cited_by_a_new_article_of_this_round():
    ref = reference("E1", 3, 3)
    assert check_cited_by(ref, new_article_paths={ARTICLE_PATH}) == [{"path": ARTICLE_PATH, "key": "k1"}]
    old = reference("E1", 3, 3)
    old["cited_by"] = [{"path": "wiki/references/old.md", "key": "k1"}]
    with pytest.raises(AssertionError, match="新文章"):
        check_cited_by(old, new_article_paths={ARTICLE_PATH})
    mixed = reference("E1", 3, 3)
    mixed["cited_by"].append({"path": "wiki/references/old.md", "key": "k2"})
    with pytest.raises(AssertionError, match="新文章"):
        check_cited_by(mixed, new_article_paths={ARTICLE_PATH})


def test_the_ask_record_requires_grounded_wiki_evidence_from_this_library():
    references = check_ask_run(ask_run(), library_id=LIBRARY_ID, question=QUESTION)
    assert references == good_references()
    for change in (
        {"library_id": OTHER_LIBRARY_ID},
        {"grounding_status": "insufficient_evidence"},
        {"evidence_layer": "raw"},
        {"run_ok": False},
        {"references": []},
        {"articles": [{"library_id": OTHER_LIBRARY_ID, "path": ARTICLE_PATH}]},
        {"retrieval": {"libraries": [{"library_id": OTHER_LIBRARY_ID}]}},
    ):
        with pytest.raises(AssertionError):
            check_ask_run(ask_run(**change), library_id=LIBRARY_ID, question=QUESTION)


def test_cross_library_references_are_refused_everywhere():
    foreign = reference("E1", 3, 3, library_id=OTHER_LIBRARY_ID)
    with pytest.raises(AssertionError, match="串库"):
        check_reference_identity(foreign, library_id=LIBRARY_ID, source_id=SOURCE_ID, source_path=SOURCE_PATH)
    foreign_refs = [reference("E1", 3, 3, library_id=OTHER_LIBRARY_ID), reference("E2", 5, 5)]
    references = check_ask_run(ask_run(references=foreign_refs), library_id=LIBRARY_ID, question=QUESTION)
    with pytest.raises(AssertionError, match="串库"):
        for ref in references:
            check_reference_identity(ref, library_id=LIBRARY_ID, source_id=SOURCE_ID, source_path=SOURCE_PATH)


def test_search_must_be_a_real_qmd_wiki_hit_of_this_round():
    run = search_run()
    hits = new_wiki_hits(run, library_id=LIBRARY_ID, query=SEARCH_WORD, new_article_paths={ARTICLE_PATH})
    assert [hit["document"]["filename"] for hit in hits] == [ARTICLE_PATH]
    for change in (
        {"qmd_unavailable": True},
        {"fallback": True},
        {"engine": "other"},
        {"mode": "other"},
        {"library_id": OTHER_LIBRARY_ID},
    ):
        with pytest.raises(AssertionError):
            new_wiki_hits(
                search_run(**change),
                library_id=LIBRARY_ID,
                query=SEARCH_WORD,
                new_article_paths={ARTICLE_PATH},
            )
    for run_bad in (
        search_run(layer="raw"),
        search_run(filename="wiki/references/old.md"),
        search_run(mapping_status="partial"),
        search_run(hit_library_id=OTHER_LIBRARY_ID),
        search_run(retrieval={"libraries": [{"library_id": OTHER_LIBRARY_ID}]}),
    ):
        with pytest.raises(AssertionError):
            new_wiki_hits(
                run_bad,
                library_id=LIBRARY_ID,
                query=SEARCH_WORD,
                new_article_paths={ARTICLE_PATH},
            )


def test_search_references_must_come_from_this_librarys_source():
    hit = new_wiki_hits(
        search_run(), library_id=LIBRARY_ID, query=SEARCH_WORD, new_article_paths={ARTICLE_PATH}
    )[0]
    for ref in hit["source_refs"]:
        check_reference_identity(ref, library_id=LIBRARY_ID, source_id=SOURCE_ID, source_path=SOURCE_PATH)
        check_reference_lines(ref, source_read(ref["start_line"], ref["end_line"]))
    foreign = good_references()
    foreign[0]["library_id"] = OTHER_LIBRARY_ID
    hit = new_wiki_hits(
        search_run(references=foreign),
        library_id=LIBRARY_ID,
        query=SEARCH_WORD,
        new_article_paths={ARTICLE_PATH},
    )[0]
    with pytest.raises(AssertionError, match="串库"):
        for ref in hit["source_refs"]:
            check_reference_identity(ref, library_id=LIBRARY_ID, source_id=SOURCE_ID, source_path=SOURCE_PATH)


def test_the_index_status_must_be_built_current_qmd_for_this_library():
    check_index_status(index_status(), library_id=LIBRARY_ID, article_count=1)
    for change in (
        {"qmd_available": False},
        {"built": False},
        {"current": False},
        {"health": "missing"},
        {"dirty": True},
        {"wiki_files": 5},
        {"last_updated_at": None},
        {"collections": {"wiki": f"lib-{OTHER_LIBRARY_ID}", "raw": f"raw-{LIBRARY_ID}"}},
    ):
        with pytest.raises(AssertionError):
            check_index_status(index_status(**change), library_id=LIBRARY_ID, article_count=1)
