"""Citations of a Wiki article (LL-L4c): reading an article, rendering its definitions and checking
each citation and the whole article against raw sources.

Synthetic sources only: no database, no service, no model. The module opens no file; the tests
hand it the lines of a raw file and answer for it in ``load``.
"""

from dataclasses import replace
from datetime import date

import pytest

from lore_library.citations import (
    Check,
    Citation,
    CitationError,
    RawSource,
    SourceLink,
    body_sha256,
    check_citation,
    normalize,
    parse_article,
    render_definition,
    verify_article,
)

RAW = "raw/articles/2026-12-20-attendance.md"
OTHER = "raw/papers/2026-12-20-overtime.md"
TITLE = "考勤制度"
ARTICLE_DIR = "wiki/references"
RAW_LINES = (
    "# 考勤制度",
    "",
    "全职员工每个工作日工作八小时。",
    "请假须提前三个工作日在系统里提交申请。",
    "加班时长按实际打卡时间计算，每月结算一次。",
    "试用期员工请假不超过三天的，由直属主管审批。",
)
LINES_53 = tuple(f"第{n}条合成记录。" for n in range(1, 54))
Q3 = "全职员工每个工作日工作八小时。"
Q4 = "请假须提前三个工作日在系统里提交申请。"
Q6 = "试用期员工请假不超过三天的，由直属主管审批。"
Q_3_4 = "每个工作日工作八小时。\n请假须提前三个工作日"
SEE_ALSO = "- [[overtime-rules|加班规定]] ([加班规定](../references/overtime-rules.md)) — 加班时长的计算"
DEFINITION = f'[^k1]: "{Q3}" — [{TITLE}](../../{RAW}#L3)'
SOURCE_LINE = f"- [{TITLE}](../../{RAW}) — 工作时间的规定"

# The sample article of the design, read as written.
SAMPLE = f"""---
title: "{TITLE}"
category: reference
sources: [{RAW}]
created: 2026-12-20
updated: 2026-12-20
tags: [hr, attendance]
confidence: high
volatility: cold
summary: "全职员工的工作时间、请假和加班规定。"
---

# 考勤制度

> 全职员工的工作时间、请假和加班规定。

## 工作时间

全职员工每个工作日工作八小时。[^k1]

{DEFINITION}

## See Also

{SEE_ALSO}

## Sources

{SOURCE_LINE}
"""


def raw(lines=RAW_LINES, path=RAW, digest=None, **fields):
    """A raw source as it was ingested: its digest is the one of its lines, ``digest`` if given."""
    lines = tuple(lines)
    digest = body_sha256(lines) if digest is None else digest
    return RawSource(path, lines, digest, "current", TITLE, **fields)


def cite(quote=Q3, start=3, end=None, path=RAW, key="k1"):
    return Citation(key, path, start, start if end is None else end, quote)


def code_of(citation, source, **options):
    return check_citation(citation, source, **options).code


def written(citations, *, sources=None, links=None, references=None):
    """The article the program writes for ``citations``: the body, one definition per citation,
    then See Also and Sources.

    ``sources`` is what goes into the front matter, ``links`` into ``## Sources`` and
    ``references`` is what the body names; each is what ``citations`` implies unless given.
    """
    cited = sorted({citation.path for citation in citations})
    sources = cited if sources is None else sources
    links = cited if links is None else links
    references = [citation.key for citation in citations] if references is None else references
    definitions = "\n".join(render_definition(citation, TITLE, ARTICLE_DIR) for citation in citations)
    listing = "\n".join(f"- [{TITLE}](../../{path}) — 工作时间的规定" for path in links)
    body = " ".join(f"规定{index}。[^{key}]" for index, key in enumerate(references, start=1))
    sections = f"## See Also\n\n{SEE_ALSO}\n\n## Sources\n\n{listing}\n"
    head = f'---\ntitle: "{TITLE}"\nsources: [{", ".join(sources)}]\n---\n\n'
    return f"{head}# 考勤制度\n\n## 工作时间\n\n{body}\n\n{definitions}\n\n{sections}"


# ---- reading an article, rendering its definitions ----------------------------------


def test_a_written_article_is_read():
    article = parse_article(SAMPLE)
    assert article.frontmatter == {
        "title": TITLE,
        "category": "reference",
        "sources": [RAW],
        "created": date(2026, 12, 20),
        "updated": date(2026, 12, 20),
        "tags": ["hr", "attendance"],
        "confidence": "high",
        "volatility": "cold",
        "summary": "全职员工的工作时间、请假和加班规定。",
    }
    assert article.body == (
        "# 考勤制度\n\n> 全职员工的工作时间、请假和加班规定。\n\n## 工作时间\n\n"
        "全职员工每个工作日工作八小时。[^k1]"
    )
    assert article.references == ("k1",)
    assert article.citations == (cite(),)
    assert article.see_also == (SEE_ALSO,)
    assert article.sources == (SourceLink(RAW, TITLE, "工作时间的规定"),)


def test_definitions_read_back_as_the_citations_they_were_rendered_from():
    """A Chinese quote, a quote that runs over two lines and a range of lines."""
    across = cite(Q_3_4, 3, 4, key="k2")
    a_range = cite("在系统里提交申请。加班时长按实际打卡时间计算", 4, 5, key="k3")
    article = parse_article(written([cite(), across, a_range]))
    assert article.citations == (
        cite(),
        Citation(
            "k2", RAW, 3, 4, "每个工作日工作八小时。请假须提前三个工作日"
        ),  # the lines are written joined
        a_range,
    )
    assert [check.ok for check in verify_article(article, lambda path: raw())] == [True, True, True]


def test_the_definition_of_a_range_names_its_first_and_last_line():
    assert render_definition(cite(Q4, 4, 5, key="k3"), TITLE, ARTICLE_DIR) == (
        f'[^k3]: "{Q4}" — [{TITLE}](../../{RAW}#L4-L5)'
    )


def test_a_quote_with_a_straight_double_quote_is_written_with_a_curly_one_and_still_checks():
    lines = ('规定"不得迟到"，记过一次。',)
    citation = cite(lines[0], 1, 1)
    assert render_definition(citation, TITLE, ARTICLE_DIR) == (
        f'[^k1]: "规定“不得迟到”，记过一次。" — [{TITLE}](../../{RAW}#L1)'
    )
    article = parse_article(written([citation]))
    assert '"' not in article.citations[0].quote
    assert verify_article(article, lambda path: raw(lines))[0].ok


def test_a_citation_that_cannot_be_written_is_refused_by_the_renderer():
    with pytest.raises(CitationError):
        render_definition(cite(path="../raw/articles/x.md"), TITLE, ARTICLE_DIR)


@pytest.mark.parametrize(
    "definition",
    [
        f'[^1]: "{Q3}" — [{TITLE}](../../{RAW}#L3)',  # the key is not k and a number
        f'[^k1]: "{Q3}" — [{TITLE}](../../notes/x.md#L3)',  # not below raw/
        f'[^k1]: "{Q3}" — [{TITLE}](../../raw/../../notes/x.md#L3)',  # a step up out of raw/
        f'[^k1]: "{Q3}" — [{TITLE}](../../{RAW}#L5-L3)',  # the first line is after the last one
        f'[^k1]: "{Q3}" — [{TITLE}](../../{RAW})',  # no line
        f'[^k1]: "{Q3}" — [{TITLE}](../../{RAW}#L0)',  # line 0
        f'[^k1]: "{Q3}\n{Q4}" — [{TITLE}](../../{RAW}#L3)',  # the quote runs over two lines
        f"[^k1]: {Q3} — [{TITLE}](../../{RAW}#L3)",  # the quote is not in quotes
    ],
)
def test_a_definition_that_is_not_written_as_this_library_writes_one_is_refused(definition):
    with pytest.raises(CitationError):
        parse_article(SAMPLE.replace(DEFINITION, definition))


def test_a_footnote_whose_key_is_not_k_and_a_number_is_refused_in_the_body():
    with pytest.raises(CitationError, match="the key is k and a number"):
        parse_article(SAMPLE.replace("八小时。[^k1]", "八小时。[^1]"))


def test_after_the_body_only_citations_follow_then_the_two_sections():
    with pytest.raises(CitationError, match="only citations are defined after the body"):
        parse_article(SAMPLE.replace(DEFINITION, f"{DEFINITION}\n还有一段正文。\n"))
    with pytest.raises(CitationError, match="defined before ## See Also"):
        parse_article(SAMPLE.replace("## See Also\n\n", f"## See Also\n\n{DEFINITION}\n\n"))
    with pytest.raises(CitationError, match="only ## See Also and ## Sources follow"):
        parse_article(SAMPLE.replace("## See Also", "## 工作时间"))


def test_the_sources_section_holds_links_to_raw_files():
    with pytest.raises(CitationError):
        parse_article(SAMPLE.replace(SOURCE_LINE, "- 一份不是链接的说明"))
    with pytest.raises(CitationError):
        parse_article(SAMPLE.replace(SOURCE_LINE, f"- [{TITLE}](../../notes/x.md) — 工作时间的规定"))


def test_a_front_matter_that_cannot_be_read_is_refused():
    with pytest.raises(CitationError):
        parse_article("# 没有文件头的文章\n")
    with pytest.raises(CitationError, match="not valid YAML"):
        parse_article(SAMPLE.replace("tags: [hr, attendance]", "tags: [hr"))


# ---- comparing a quote with the lines ------------------------------------------------


def test_a_quote_is_compared_after_four_normalizations():
    assert normalize("Ａ Ｂ\nＣ*｀_~<>“x”") == 'ABC"x"'


@pytest.mark.parametrize(
    ("lines", "quote"),
    [
        (["每天工作８小时，共４０小时。"], "每天工作8小时，共40小时。"),  # fullwidth digits made halfwidth
        (
            ["全职员工  每个", "工作日 工作八小时。"],
            "全职员工每个工作日工作八小时。",
        ),  # spaces and a line break
        (["**加班**时长按`实际`_打卡_时间计算。"], "加班时长按实际打卡时间计算。"),  # emphasis marks removed
        (["规定“不得迟到”，违者记过。"], '规定"不得迟到"，违者记过。'),  # a curly quote made straight
    ],
)
def test_a_quote_matches_the_lines_once_both_are_normalized(lines, quote):
    assert check_citation(cite(quote, 1, len(lines)), raw(lines)).ok


def test_digits_must_be_written_as_the_source_writes_them():
    assert code_of(cite("全职员工每个工作日工作 8 小时。"), raw()) == "quote_not_found"


# ---- the rules for one citation, in their order --------------------------------------


@pytest.mark.parametrize(
    "citation",
    [
        cite(key="1"),
        cite(key="note"),
        cite(key="K1"),
        cite(path="notes/2026-12-20-attendance.md"),
        cite(path="../raw/articles/x.md"),
        cite(path="raw/../notes/x.md"),
        cite(path="/raw/articles/x.md"),
        cite(path="raw//x.md"),
        cite(start=0),
        cite(start=-1),
        cite(start="3"),
        cite(start=True),
        cite(start=1.5),
        cite(start=5, end=3),
    ],
)
def test_a_citation_not_written_as_this_library_writes_one_is_invalid(citation):
    assert check_citation(citation, raw()) == Check(citation, False, "invalid_citation", None, None)


def test_the_raw_file_must_exist():
    assert check_citation(cite(), None) == Check(cite(), False, "source_not_found", None, None)
    assert verify_article(parse_article(SAMPLE), lambda path: None) == [
        Check(cite(), False, "source_not_found", None, None)
    ]


def test_the_lines_must_lie_inside_the_body():
    assert check_citation(cite(Q6, 6), raw()).ok  # the last line
    citation = cite(Q6, 6, 7)
    assert check_citation(citation, raw()) == Check(citation, False, "line_range_out_of_bounds", None, None)


def test_a_range_of_more_than_50_lines_is_too_large():
    quote = "第1条合成记录。"
    assert check_citation(cite(quote, 1, 50), raw(LINES_53)).ok
    assert code_of(cite(quote, 1, 51), raw(LINES_53)) == "range_too_large"


def test_the_body_must_be_the_one_that_was_ingested():
    assert code_of(cite(), raw(digest="0" * 64)) == "content_hash_mismatch"


def test_a_quote_must_be_long_enough():
    assert check_citation(cite("工作八小时。"), raw()).ok  # six characters
    assert code_of(cite("八小时。"), raw()) == "quote_too_short"
    assert code_of(cite("**八小时**。"), raw()) == "quote_too_short"  # five once normalized


def test_the_quote_must_be_in_the_cited_lines():
    assert code_of(cite(Q4), raw()) == "quote_not_found"  # line 4, cited as line 3
    assert code_of(cite("每个工作日工作八小时。\n提交申请。", 3, 4), raw()) == "quote_not_found"


@pytest.mark.parametrize(
    ("citation", "source", "code"),
    [
        # Two faults at once: the rule that is checked first is the one reported.
        (cite("短", 99, 100, path="notes/x.md"), None, "invalid_citation"),  # 1 before 2, 3 and 6
        (cite("短", 99, 100), None, "source_not_found"),  # 2 before 3 and 6
        (
            cite("短", 60, 120),
            raw(LINES_53, digest="0" * 64),
            "line_range_out_of_bounds",
        ),  # 3 before 4, 5
        (cite("短", 1, 51), raw(LINES_53, digest="0" * 64), "range_too_large"),  # 4 before 5 and 6
        (cite("短"), raw(digest="0" * 64), "content_hash_mismatch"),  # 5 before 6
        (cite("短句"), raw(), "quote_too_short"),  # 6 before 7
    ],
)
def test_the_first_rule_a_citation_fails_decides_the_code(citation, source, code):
    assert code_of(citation, source) == code


def test_at_compile_time_the_model_must_have_been_shown_the_lines():
    citation = cite(Q_3_4, 3, 4)
    assert check_citation(citation, raw(), allowed=((1, 5),)).ok
    assert check_citation(citation, raw(), allowed=((1, 3), (4, 6))).ok  # two ranges side by side
    assert code_of(citation, raw(), allowed=((1, 3),)) == "invalid_citation"
    assert code_of(citation, raw(), allowed=((4, 6),)) == "invalid_citation"
    assert check_citation(citation, raw(), allowed=()).ok  # not compiling: rule 8 is not checked
    # Rules 6 and 7 come before rule 8.
    assert code_of(cite("短"), raw(), allowed=((1, 3),)) == "quote_too_short"
    assert code_of(cite("不在这些行里的引文"), raw(), allowed=((1, 3),)) == "quote_not_found"


def test_a_whole_article_is_checked_against_what_the_model_was_shown():
    other_quote = "加班时长每月结算一次。"
    citations = (cite(Q_3_4, 3, 4), cite(other_quote, 1, 1, path=OTHER, key="k2"))
    sources = {RAW: raw(), OTHER: raw([other_quote], path=OTHER)}
    article = parse_article(written(citations))

    def outcomes(**options):
        return [check.ok for check in verify_article(article, sources.get, **options)]

    assert outcomes() == [True, True]  # not compiling
    assert outcomes(shown={RAW: ((3, 4),), OTHER: ((1, 1),)}) == [True, True]
    assert outcomes(shown={RAW: ((1, 3),), OTHER: ((2, 5),)}) == [False, False]
    assert outcomes(shown={}) == [False, False]  # the model was shown no line of either file
    checks = verify_article(article, sources.get, shown={RAW: ((1, 3),)})
    assert checks[0] == Check(article.citations[0], False, "invalid_citation", 3, None, "current")


@pytest.mark.parametrize("status", ["superseded", "expired"])
def test_a_superseded_or_expired_source_is_checked_like_a_current_one(status):
    source = RawSource(RAW, RAW_LINES, body_sha256(RAW_LINES), status, TITLE)
    assert check_citation(cite(), source) == Check(cite(), True, None, 3, None, status)


# ---- the whole article ---------------------------------------------------------------


def test_every_citation_is_checked_and_each_raw_file_is_loaded_once():
    asked = []
    citations = (cite(), cite(Q4, 4, 4, key="k2"))
    source = RawSource(RAW, RAW_LINES, body_sha256(RAW_LINES), "current", TITLE, 8, lambda line: 1)
    checks = verify_article(parse_article(written(citations)), lambda path: asked.append(path) or source)
    assert checks == [
        Check(citations[0], True, None, 11, 1, "current"),
        Check(citations[1], True, None, 12, 1, "current"),
    ]
    assert asked == [RAW]


def test_a_citation_the_body_names_must_be_defined_and_the_reverse():
    citation, second = cite(), cite(Q4, 4, 4, key="k2")
    with pytest.raises(CitationError):
        parse_article(written([citation], references=["k1", "k2"]))  # named and not defined
    with pytest.raises(CitationError):
        parse_article(written([citation, second], references=["k1"]))  # defined and not named

    whole = parse_article(written([citation, second]))  # already read: the whole-article check refuses it too
    for references, message in [
        (("k1", "k3"), r"\[\^k3\] is named in the article and not defined"),
        (("k1",), r"\[\^k2\] is defined and not named in the article"),
        (("k1", "k1", "k2"), r"\[\^k1\] is named 2 times"),
    ]:
        with pytest.raises(CitationError, match=message):
            verify_article(replace(whole, references=references), lambda path: None)


@pytest.mark.parametrize(
    "section",
    [
        "## Sources",  # [^k2] in the note of a source
        "## See Also",  # [^k2] in a line of See Also
    ],
)
def test_a_key_that_only_the_two_sections_name_does_not_make_the_citation_named(section):
    """Only the body names a citation: a definition the body does not name is refused."""
    text = written([cite(), cite(Q4, 4, 4, key="k2")], references=["k1"])
    note = "工作时间的规定" if section == "## Sources" else "加班时长的计算"
    text = text.replace(note, f"{note}[^k2]", 1)
    before, _ = text.split("## See Also")
    assert before.count("[^k2]") == before.count("[^k2]: ") == 1  # the body does not name k2
    assert f"{note}[^k2]" in text  # the section does

    with pytest.raises(CitationError, match=r"\[\^k2\] is defined and not named in the article"):
        parse_article(text)


def test_a_footnote_whose_key_is_not_k_and_a_number_is_refused_in_the_two_sections():
    for note in ("工作时间的规定", "加班时长的计算"):
        with pytest.raises(CitationError, match="the key is k and a number"):
            parse_article(written([cite()]).replace(note, f"{note}[^1]", 1))


def test_the_sources_of_the_front_matter_are_the_raw_files_cited():
    extra = parse_article(written([cite()], sources=[RAW, OTHER]))  # one entry too many
    missing = parse_article(written([cite()], sources=[OTHER]))  # one entry too few
    for article in (extra, missing):
        with pytest.raises(CitationError, match="sources of the front matter"):
            verify_article(article, lambda path: None)
    whole = parse_article(written([cite()]))
    for sources in (RAW, None):  # not a list of paths
        with pytest.raises(CitationError, match="does not list its sources"):
            verify_article(
                replace(whole, frontmatter={**whole.frontmatter, "sources": sources}), lambda path: None
            )


def test_the_links_of_the_sources_section_are_the_sources():
    for links in ([RAW, OTHER], [OTHER], []):
        article = parse_article(written([cite()], links=links))
        with pytest.raises(CitationError, match="links of ## Sources"):
            verify_article(article, lambda path: None)


def test_an_article_that_cites_nothing_is_refused():
    with pytest.raises(CitationError, match="cites no line"):
        verify_article(parse_article(written([])), lambda path: None)
