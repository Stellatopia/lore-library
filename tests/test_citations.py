"""Citations of an article, each checked against the lines of its source (LL-L4c).

Synthetic data only: no database, no service, no model.
"""

import hashlib
import posixpath
from dataclasses import replace

import pytest

from lore_library import frontmatter
from lore_library.citations import (
    MAX_CITATION_LINES,
    Article,
    Citation,
    CitationError,
    QuoteLocation,
    RawSource,
    check_citation,
    clean_quote,
    footnote_keys,
    locate_quote,
    make_citation,
    normalize,
    parse_article,
    render_definition,
    resolve_path,
    split_lines,
    verify_article,
)
from lore_library.frontmatter import FrontmatterError

DIR = "wiki/references"
RAW = "raw/articles/2026-12-20-attendance.md"
TITLE = "考勤制度"
HOURS = "全职员工每个工作日工作八小时。"
LEAVE = "请假需提前一天在系统里提交，*部门负责人*审批。"
LINES = (
    "# 考勤制度",
    "",
    HOURS,
    "工作时间：上午九点到下午六点。",
    LEAVE,
    "加班时长的计算见 `overtime` 规定。",
    "",
    "## 请假",
)
BODY = "\n".join(LINES) + "\n"


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def source(**changes):
    """The source of ``RAW``, with no hash recorded and no pages, unless changed."""
    return replace(RawSource(RAW, BODY, None, "current", TITLE), **changes)


def stored(**changes):
    """The source of ``RAW`` with the hash of its body recorded."""
    return source(body_sha256=sha256(BODY), **changes)


def _long_source():
    """The source of ``RAW`` with 79 lines, enough for a range that is too large."""
    return source(body="\n".join(f"第 {number} 行的规定说明文字。" for number in range(1, 80)) + "\n")


def citation(key="k1", start=3, end=3, quote=HOURS, **changes):
    """A citation of ``RAW``, unless changed."""
    return replace(Citation(key, RAW, start, end, quote), **changes)


def definition(key, quote, lines, path=RAW, title=TITLE):
    """The line that defines a citation, written by hand in the fixed form."""
    return f'[^{key}]: "{quote}" — [{title}]({target(path, lines)})'


def target(path, fragment=""):
    """The link to a file as the article writes it: from ``DIR``, and between ``<`` and ``>`` when
    it holds a space or a parenthesis."""
    relative = posixpath.relpath(path, DIR) + fragment
    return f"<{relative}>" if any(character in relative for character in " ()") else relative


def article_text(body="", definitions=(), sources=None, sources_section=None):
    """The file of an article. ``sources`` is the field of the front matter and ``sources_section``
    is what ## Sources links to; both name ``RAW`` unless given."""
    sources = [RAW] if sources is None else sources
    sources_section = sources if sources_section is None else sources_section
    links = "\n".join(f"- [{TITLE}]({target(path)}) — 说明" for path in sources_section)
    return "\n".join(
        (
            "---",
            frontmatter.dump({"title": TITLE, "category": "reference", "sources": sources}),
            "---",
            "",
            "# 考勤制度",
            "",
            "> 摘要",
            "",
            body,
            "",
            *definitions,
            "",
            "## See Also",
            "",
            "- [[overtime-rules|加班规定]] ([加班规定](../references/overtime-rules.md)) — 加班时长的计算",
            "",
            "## Sources",
            "",
            links,
            "",
        )
    )


def codes(result):
    """The code of every citation that failed and of every error of the article, in order."""
    return [check.code for check in result.checks if not check.ok] + [error.code for error in result.errors]


# ---- the main path -------------------------------------------------------------------


def test_an_article_is_read_into_all_its_parts():
    text = article_text(
        f"## 工作时间\n\n{HOURS}[^k2]\n\n请假要审批。[^k1]\n\n加班另算。[^k3]",
        [
            definition("k3", "加班时长的计算见", "#L6"),
            definition("k1", LEAVE, "#L5"),
            definition("k2", f"{HOURS} 工作时间：上午九点到下午六点。", "#L3-L4"),
        ],
    )

    article = parse_article(text, DIR)

    assert text == f"---\n{frontmatter.dump(article.frontmatter)}\n---\n\n{article.body}"
    assert article.dir == DIR
    assert article.frontmatter == {"title": TITLE, "category": "reference", "sources": [RAW]}
    assert article.citations == (
        Citation("k1", RAW, 5, 5, LEAVE),
        Citation("k2", RAW, 3, 4, f"{HOURS} 工作时间：上午九点到下午六点。"),
        Citation("k3", RAW, 6, 6, "加班时长的计算见"),
    )
    # Line numbers are those of the file: the front matter and the empty line after it take 6.
    assert article.body_start_line == 7
    assert article.markers == ((13, "k2"), (15, "k1"), (17, "k3"))
    assert article.see_also == ("overtime-rules",)
    assert article.sources_section == (RAW,)


@pytest.mark.parametrize(
    ("start", "end", "quote", "written"),
    [
        (3, 3, HOURS, f'[^k1]: "{HOURS}" — [{TITLE}](../../raw/articles/2026-12-20-attendance.md#L3)'),
        (
            3,
            4,
            f"{HOURS}\n   工作时间：上午九点到下午六点。",
            f'[^k1]: "{HOURS} 工作时间：上午九点到下午六点。" — '
            f"[{TITLE}](../../raw/articles/2026-12-20-attendance.md#L3-L4)",
        ),
    ],
)
def test_a_citation_the_program_makes_reads_back_as_it_was(start, end, quote, written):
    made = make_citation("k1", RAW, start, end, quote, DIR)

    line = render_definition(made, TITLE, DIR)

    assert line == written
    assert parse_article(article_text(f"{HOURS}[^k1]", [line]), DIR).citations == (made,)


def test_an_article_whose_citations_hold_passes():
    text = article_text(
        f"{HOURS}[^k1]\n\n请假要审批。[^k2]", [definition("k1", HOURS, "#L3"), definition("k2", LEAVE, "#L5")]
    )

    result = verify_article(parse_article(text, DIR), lambda path: source())

    assert result.ok
    assert result.errors == ()
    assert [(check.ok, check.code) for check in result.checks] == [(True, None), (True, None)]


def test_the_article_of_the_design_is_read_and_passes():
    text = f"""---
title: "{TITLE}"
category: "reference"
sources: ["{RAW}"]
created: "2026-12-20"
updated: "2026-12-20"
tags: ["hr", "attendance"]
confidence: "high"
volatility: "cold"
summary: "全职员工的工作时间、请假和加班规定。"
---

# {TITLE}

> 全职员工的工作时间、请假和加班规定。

## 工作时间

{HOURS}[^k1]

[^k1]: "{HOURS}" — [{TITLE}](../../raw/articles/2026-12-20-attendance.md#L3)

## See Also

- [[overtime-rules|加班规定]] ([加班规定](../references/overtime-rules.md)) — 加班时长的计算

## Sources

- [{TITLE}](../../raw/articles/2026-12-20-attendance.md) — 工作时间的规定
"""
    article = parse_article(text, DIR)

    assert article.citations == (Citation("k1", RAW, 3, 3, HOURS),)
    # The front matter and the empty line after it take 12 lines: the body starts at line 13.
    assert article.body_start_line == 13
    assert article.markers == ((19, "k1"),)
    assert article.see_also == ("overtime-rules",)
    assert article.sources_section == (RAW,)
    assert verify_article(article, lambda path: source()).ok


def test_a_check_that_passes_tells_where_the_lines_are():
    pages = RawSource(
        RAW, BODY, None, "current", TITLE, line_offset=11, page_of_line=lambda line: 1 + line // 5
    )

    check = check_citation(citation(start=3, end=5), pages)

    assert (check.ok, check.code, check.detail) == (True, None, "")
    assert (check.file_line_start, check.file_line_end, check.page) == (14, 16, 1)


@pytest.mark.parametrize(
    ("cited", "of", "code"),
    [
        (citation(start=5, end=3), source(), "invalid_line_range"),
        (citation(end=9), source(), "line_range_out_of_bounds"),
        (citation(start=1, end=MAX_CITATION_LINES + 1), _long_source(), "range_too_large"),
        (citation(quote="八小时"), source(), "quote_too_short"),
        (citation(quote="兼职员工每个工作日工作四小时。"), source(), "quote_not_found"),
    ],
)
def test_a_citation_fails_with_the_code_of_the_first_rule_it_breaks(cited, of, code):
    check = check_citation(cited, of)

    assert (check.ok, check.code) == (False, code)
    assert (check.file_line_start, check.file_line_end, check.page) == (None, None, None)


def test_a_body_that_changed_since_it_was_stored_fails_the_hash():
    # The quote is in the body as it is now, so only the hash tells that the source was changed.
    changed = replace(stored(), body=BODY.replace("八", "七", 1))

    check = check_citation(citation(quote=HOURS.replace("八", "七")), changed)

    assert (check.ok, check.code) == (False, "content_hash_mismatch")
    # The same body with its own hash recorded, and a source that recorded no hash, both pass.
    assert check_citation(check.citation, source(body=changed.body, body_sha256=sha256(changed.body))).ok
    assert check_citation(check.citation, source(body=changed.body)).ok


def test_a_source_that_is_not_there_is_not_found():
    text = article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")])

    result = verify_article(parse_article(text, DIR), lambda path: None)

    assert (result.ok, codes(result)) == (False, ["source_not_found"])
    assert result.checks[0].citation == citation()


# ---- the edges ------------------------------------------------------------------------

OTHER = "raw/notes/2026-12-21-meeting.md"
LINK = f"../../{RAW}"  # the link to RAW from the article, before the #L…


def refused(call, *args, **kwargs):
    """Call and give the CitationError it raises, after making sure it raises one."""
    with pytest.raises(CitationError) as raised:
        call(*args, **kwargs)
    return raised.value


def checked(text, **kwargs):
    """The article of ``text`` verified, every cited file being ``BODY`` under its own path."""
    return verify_article(parse_article(text, DIR), lambda path: replace(source(), path=path), **kwargs)


def problems(text):
    """The code and the key of every error of the article in ``text``, in order."""
    return [(error.code, error.key) for error in checked(text).errors]


def test_code_blocks_are_not_read():
    text = article_text(
        "```\n"
        '[^k2]: "代码里的定义" — [标题](../../raw/articles/2026-12-20-attendance.md#L1)\n'
        "[^k1] 在代码里的标记\n"
        "```\n"
        "~~~text\n"
        '[^k3]: "也是代码，里面的 ``` 不结束它" — [标题](../../raw/articles/x.md#L1)\n'
        "```\n"
        "~~~\n"
        f"{HOURS}[^k1]",
        [definition("k1", HOURS, "#L3")],
    )
    article = parse_article(text, DIR)

    assert article.citations == (citation(),)
    assert article.markers == ((19, "k1"),)
    assert verify_article(article, lambda path: source()).ok


@pytest.mark.parametrize(
    ("front", "body_start_line", "number"),
    [
        ("---\ntitle: 考勤制度\n---\n\n", 5, 5),
        ("---\ntitle: 考勤制度\n---\n", 4, 4),
        ("", 1, 1),
        ("---\n---\n\n", 4, 4),
    ],
)
def test_markers_are_on_the_lines_of_the_file_the_front_matter_counted(front, body_start_line, number):
    # The line of a marker is the line an editor, Git or QMD gives: the file's own.
    text = f'{front}{HOURS}[^k1]\n\n[^k1]: "{HOURS}" — [{TITLE}]({LINK}#L3)\n'
    article = parse_article(text, DIR)

    assert article.body_start_line == body_start_line
    assert split_lines(article.body)[0] == text.split("\n")[body_start_line - 1]
    assert article.markers == ((number, "k1"),)
    assert article.citations == (citation(),)
    # The line inside the body is that number minus body_start_line plus 1.
    assert article.markers[0][0] - article.body_start_line + 1 == 1


def test_inline_code_is_not_read():
    text = article_text(
        "脚注写成 `[^note1]`，``a ` [^k2]`` 也只是例子。\n\n"
        f"{HOURS}[^k1]\n\n"
        "没有闭合的 ` 不是代码，[^k3] 在它后面。",
        [definition("k1", HOURS, "#L3"), definition("k3", "加班时长的计算见", "#L6")],
    )
    article = parse_article(text, DIR)

    assert article.markers == ((13, "k1"), (15, "k3"))
    assert verify_article(article, lambda path: source()).ok


def test_white_space_at_the_end_of_a_line_does_not_stop_the_article_from_being_read():
    clean = article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")])
    hand_edited = (
        clean.replace(f"{HOURS}[^k1]", f"{HOURS}[^k1]  ", 1)
        .replace("#L3)\n", "#L3)  \n", 1)
        .replace("## Sources\n", "## Sources  \n", 1)
        .replace("— 说明\n", "— 说明\t\n", 1)
    )
    assert hand_edited != clean
    article = parse_article(hand_edited, DIR)

    assert article.citations == parse_article(clean, DIR).citations == (citation(),)
    assert article.markers == parse_article(clean, DIR).markers
    # The body itself is given as it is, the white space included.
    assert split_lines(article.body)[4] == f"{HOURS}[^k1]  "
    assert split_lines(article.body)[6] == definition("k1", HOURS, "#L3") + "  "
    assert article.sources_section == (RAW,)
    assert verify_article(article, lambda path: source()).ok


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("２０２４年１２月２０日", "2024年12月20日"),
        ("每天 八小时\n　半天", "每天八小时半天"),
        ("**八小时**_加班_`另`算~见~<规定>", "八小时加班另算见规定"),
        ("“八小时”„七小时“", '"八小时""七小时"'),
        ("‘请假’‚审批’", "'请假''审批'"),
    ],
)
def test_normalize_takes_out_what_differs_between_a_quote_and_the_original(text, expected):
    assert normalize(text) == expected


@pytest.mark.parametrize(
    "quote",
    [
        "他说“２０２４年起每日八小时”",
        "2024 年起每日\n　八小时",
        "提交，**部门负责人** `_审批_`。",
        "上午九点到下午六点。 请假需提前一天",
    ],
)
def test_a_quote_that_differs_in_what_normalize_takes_out_still_passes(quote):
    original = source(body=BODY.replace("工作时间：上午", '他说"２０２４年起每日八小时"。工作时间：上午'))

    assert check_citation(citation(start=3, end=5, quote=quote), original).ok


def test_the_digits_of_a_quote_must_be_those_of_the_original():
    original = source(body=BODY.replace("工作时间：上午", '他说"２０２４年起每日八小时"。工作时间：上午'))

    check = check_citation(citation(quote="2023 年起每日八小时"), original)

    assert (check.ok, check.code) == (False, "quote_not_found")


def test_a_quote_that_is_one_continuous_passage_is_located_on_its_lines():
    assert locate_quote(BODY, HOURS) == QuoteLocation((3,), True)
    assert locate_quote(BODY, "每个工作日工作八小时。\n工作时间：上午九点到下午六点。") == QuoteLocation(
        (3, 4), True
    )
    assert locate_quote(BODY, "部门负责人审批。\n加班时长的计算见") == QuoteLocation((5, 6), True)


def test_a_quote_that_skips_lines_is_located_by_each_line_and_not_continuous():
    quote = f"{HOURS}\n{LEAVE}"

    assert locate_quote(BODY, quote) == QuoteLocation((3, 5), False)


def test_a_quote_that_is_not_in_the_body_has_no_location():
    assert locate_quote(BODY, "没有这样的一行字。") is None
    assert locate_quote(BODY, "   ") is None


def test_a_range_of_exactly_50_lines_and_a_quote_of_exactly_6_characters_pass():
    long = _long_source()

    assert check_citation(citation(start=1, end=MAX_CITATION_LINES, quote="第 1 行的规定说明文字"), long).ok
    assert (
        check_citation(
            citation(start=2, end=MAX_CITATION_LINES + 2, quote="第 2 行的规定说明文字"), long
        ).code
        == "range_too_large"
    )
    assert check_citation(citation(quote="每个工作日工"), source()).ok
    assert check_citation(citation(quote="每个工作日"), source()).code == "quote_too_short"


def test_footnote_keys_are_read_by_the_rules_of_parse_article():
    body = '正文[^k1] 和 `代码 [^k2]`。\n```\n[^k3]\n```\n[^k4]: "引文" — [标题](x)\n又一句[^k18b]。\n'

    assert footnote_keys(body) == ("k1", "k18b")


@pytest.mark.parametrize(
    ("cited", "of", "shown", "code"),
    [
        (citation(start=5, end=3), None, None, "invalid_line_range"),
        (citation(end=9), None, None, "source_not_found"),
        (citation(start=70, end=80), _long_source(), None, "line_range_out_of_bounds"),
        (citation(start=1, end=51, quote="不在"), _long_source(), ((1, 51),), "range_too_large"),
        (
            citation(quote="七小时", start=3, end=4),
            stored(body=BODY.replace("八", "七", 1)),
            None,
            "content_hash_mismatch",
        ),
        (citation(start=6, end=6, quote="计算见"), source(), ((6, 6),), "quote_too_short"),
        (
            citation(start=6, end=6, quote="兼职员工每个工作日工作四小时。"),
            source(),
            ((6, 6),),
            "quote_not_found",
        ),
        (citation(start=6, end=6, quote="加班时长的计算见"), source(), ((1, 5),), "lines_not_shown"),
    ],
)
def test_when_a_citation_breaks_more_than_one_rule_the_first_counts(cited, of, shown, code):
    article = Article(DIR, {}, "", (cited,), 1, ((1, cited.key),), (), (cited.path,))

    result = verify_article(article, lambda path: of, shown={RAW: shown} if shown else None)

    assert [(check.ok, check.code) for check in result.checks] == [(False, code)]


def test_only_lines_that_lie_wholly_in_what_was_shown_pass():
    across = citation(start=5, end=6, quote="部门负责人审批。加班时长的计算见")

    assert check_citation(across, source(), shown=((1, 2), (4, 6))).ok
    assert check_citation(across, source(), shown=None).ok
    # A range that is only partly inside, or beside, what was shown fails all the same.
    for shown in ((), ((1, 5),), ((6, 6),), ((1, 4), (6, 8))):
        assert check_citation(across, source(), shown=shown).code == "lines_not_shown"


def test_the_shown_lines_are_looked_up_by_the_path_of_each_source():
    text = article_text(
        f"{HOURS}[^k1]\n\n加班另算。[^k2]",
        [definition("k1", HOURS, "#L3"), definition("k2", "加班时长的计算见", "#L6")],
    )

    result = verify_article(parse_article(text, DIR), lambda path: source(), shown={RAW: ((3, 3),)})
    nothing = verify_article(parse_article(text, DIR), lambda path: source(), shown={OTHER: ((3, 6),)})

    assert [(check.ok, check.code) for check in result.checks] == [(True, None), (False, "lines_not_shown")]
    assert codes(nothing) == ["lines_not_shown", "lines_not_shown"]


@pytest.mark.parametrize("status", ["superseded", "expired"])
def test_a_source_that_expired_or_was_replaced_is_checked_like_any_other(status):
    check = check_citation(citation(), source(status=status, line_offset=2))
    # With pages, the check still tells where the lines are and on what page.
    pages = RawSource(RAW, BODY, None, status, TITLE, line_offset=11, page_of_line=lambda line: 1 + line // 5)

    with_pages = check_citation(citation(start=3, end=5), pages)

    assert (with_pages.ok, with_pages.file_line_start, with_pages.page) == (True, 14, 1)

    assert (check.ok, check.code) == (True, None)
    assert (check.file_line_start, check.file_line_end, check.page) == (5, 5, None)


def test_a_marker_without_a_definition_and_a_definition_without_a_marker():
    body = f"{HOURS}[^k1]\n\n请假要审批。[^k2]"
    result = checked(article_text(body, [definition("k1", HOURS, "#L3")]))
    twice = checked(
        article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3"), definition("k1", LEAVE, "#L5")])
    )
    unreferenced = checked(
        article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3"), definition("k2", LEAVE, "#L5")])
    )

    assert [(error.code, error.key, error.detail) for error in result.errors] == [
        ("citation_key_mismatch", "k2", "footnote k2 is in the body and is not defined")
    ]
    assert [(error.code, error.key, error.detail) for error in twice.errors] == [
        ("citation_key_mismatch", "k1", "footnote k1 is defined 2 times")
    ]
    assert [(error.code, error.key, error.detail) for error in unreferenced.errors] == [
        ("citation_key_mismatch", "k2", "footnote k2 is defined and is not in the body")
    ]
    # Every citation that is defined holds; the article fails on its footnotes alone.
    assert result.ok is False and all(check.ok for check in result.checks)


def test_sources_must_name_the_cited_files_and_no_others():
    extra = article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")], sources=[RAW, OTHER])
    missing = article_text(
        f"{HOURS}[^k1]\n\n加班另算。[^k2]",
        [definition("k1", HOURS, "#L3"), definition("k2", "加班时长的计算见", "#L6", path=OTHER)],
        sources=[RAW],
    )

    assert problems(extra) == [("sources_mismatch", None)]
    assert checked(extra).errors[0].detail == f"only in sources: {OTHER}"
    assert problems(missing) == [("sources_mismatch", None)]
    assert checked(missing).errors[0].detail == f"only in the cited files: {OTHER}"


def test_the_sources_section_must_name_the_same_files():
    added = article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")], sources_section=[RAW, OTHER])
    left_out = article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")], sources_section=[])

    assert problems(added) == [("sources_section_mismatch", None)]
    assert problems(left_out) == [("sources_section_mismatch", None)]


def test_an_article_without_citations_fails():
    empty = article_text("这篇没有引用。", [], sources=[], sources_section=[])
    # What llm-wiki writes after --fix: the sources are filled in, but nothing is cited.
    filled = article_text("这篇没有引用。", [])

    assert problems(empty) == [("no_citations", None)]
    assert problems(filled) == [("no_citations", None), ("sources_mismatch", None)]


def test_sources_that_are_not_a_list_fail_both_checks():
    article = parse_article(article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")]), DIR)
    article = replace(article, frontmatter={**article.frontmatter, "sources": RAW})

    result = verify_article(article, lambda path: source())

    assert [(error.code, error.key) for error in result.errors] == [
        ("sources_mismatch", None),
        ("sources_section_mismatch", None),
    ]


def test_citations_are_in_the_order_of_their_number_and_markers_in_the_order_of_the_body():
    text = article_text(
        "一[^k10]\n\n二[^k2]\n\n三[^k1]",
        [
            definition("k10", LEAVE, "#L5"),
            definition("k1", HOURS, "#L3"),
            definition("k2", "工作时间：", "#L4"),
        ],
    )
    article = parse_article(text, DIR)

    assert [citation.key for citation in article.citations] == ["k1", "k2", "k10"]
    assert article.markers == ((11, "k10"), (13, "k2"), (15, "k1"))
    assert [check.citation.key for check in verify_article(article, lambda path: source()).checks] == [
        "k1",
        "k2",
        "k10",
    ]


def test_a_footnote_that_the_body_names_twice_is_still_paired():
    text = article_text(f"{HOURS}[^k1]\n\n还是这句。[^k1]", [definition("k1", HOURS, "#L3")])
    article = parse_article(text, DIR)

    assert article.markers == ((11, "k1"), (13, "k1"))
    assert verify_article(article, lambda path: source()).ok


def test_wikilinks_are_read_only_under_see_also():
    text = article_text(
        f"见 [[overtime-rules]]。{HOURS}[^k1]",
        [definition("k1", HOURS, "#L3")],
        sources_section=[OTHER, RAW],
    )
    article = parse_article(text, DIR)

    assert article.see_also == ("overtime-rules",)
    assert article.sources_section == (OTHER, RAW)


@pytest.mark.parametrize("path", ["raw/notes/Meeting Notes.md", "raw/notes/Meeting (1).md"])
def test_a_raw_file_whose_name_has_a_space_or_a_parenthesis_is_linked_between_angle_brackets(path):
    made = make_citation("k1", path, 3, 3, HOURS, DIR)
    line = render_definition(made, "会议记录", DIR)
    article = parse_article(
        article_text(f"{HOURS}[^k1]", [line], sources=[path], sources_section=[path]), DIR
    )

    assert line == f'[^k1]: "{HOURS}" — [会议记录](<{posixpath.relpath(path, DIR)}#L3>)'
    assert article.citations == (made,)
    assert (article.frontmatter["sources"], article.sources_section) == ([path], (path,))


def test_brackets_in_the_title_do_not_end_the_name_of_the_link():
    line = render_definition(citation(), "考勤[制度]规定", DIR)

    assert line == f'[^k1]: "{HOURS}" — [考勤［制度］规定](../../raw/articles/2026-12-20-attendance.md#L3)'
    assert parse_article(article_text(f"{HOURS}[^k1]", [line]), DIR).citations == (citation(),)


def test_an_article_at_the_root_of_the_wiki_links_a_raw_file_by_its_path():
    made = make_citation("k1", RAW, 3, 5, HOURS, "")
    line = render_definition(made, TITLE, "")
    text = article_text(f"{HOURS}[^k1]", [line]).replace("../../raw/", "raw/")

    assert line == f'[^k1]: "{HOURS}" — [{TITLE}](raw/articles/2026-12-20-attendance.md#L3-L5)'
    article = parse_article(text, "")
    assert article.citations == (Citation("k1", RAW, 3, 5, HOURS),)
    assert article.sources_section == (RAW,)


def test_a_quote_that_would_not_read_back_is_not_rendered():
    error = refused(render_definition, citation(quote='他说"你好"'), TITLE, DIR)

    assert (error.code, error.key) == ("invalid_citation", "k1")
    assert refused(render_definition, citation(quote="两行\n引文"), TITLE, DIR).key == "k1"
    # What a model hands back is cleaned first, so it reaches render_definition written the safe way.
    made = make_citation("k1", RAW, 3, 3, '  他说"你好"，\n  每天。 ', DIR)
    assert made == citation(quote="他说”你好”， 每天。")
    article = parse_article(article_text(f"{HOURS}[^k1]", [render_definition(made, TITLE, DIR)]), DIR)
    assert article.citations == (made,)


def test_whether_the_first_line_is_before_the_last_is_left_to_the_check():
    made = make_citation("k1", RAW, 5, 3, HOURS, DIR)

    assert made == citation(start=5, end=3)
    assert check_citation(made, source()).code == "invalid_line_range"


def test_a_source_that_is_another_file_than_the_citation_names_is_refused():
    error = refused(check_citation, citation(), source(path=OTHER))

    assert (error.code, error.key) == ("invalid_citation", "k1")


@pytest.mark.parametrize(
    ("changes", "key"),
    [
        ({"key": "note1"}, None),
        ({"key": "k"}, None),
        ({"key": "K1"}, None),
        ({"key": 1}, None),
        ({"path": "../../concepts/overtime-rules.md"}, "k1"),
        ({"path": "raw/../notes/x.md"}, "k1"),
        ({"start_line": "3"}, "k1"),
        ({"end_line": 3.0}, "k1"),
        ({"start_line": True}, "k1"),
        ({"quote": [HOURS]}, "k1"),
    ],
)
def test_make_citation_refuses_what_is_not_written_the_fixed_way(changes, key):
    arguments = {
        "key": "k1",
        "path": "../../raw/articles/2026-12-20-attendance.md",
        "start_line": 3,
        "end_line": 3,
        "quote": HOURS,
        "article_dir": DIR,
        **changes,
    }

    error = refused(make_citation, **arguments)

    assert (error.code, error.key) == ("invalid_citation", key)


@pytest.mark.parametrize(
    ("body", "lines", "key"),
    [
        ("正文[^note1]。", [], None),
        ("正文[^k]。", [], None),
        ("", [f'[^k1]: "引文" — [标题]({LINK})'], "k1"),
        ("", [f'[^k1]: "引文" - [标题]({LINK}#L3)'], "k1"),
        ("", [f'[^k1]: "引文" — [标题]({LINK}#L3) 还有别的'], "k1"),
        ("", [f"[^k1]: 引文 — [标题]({LINK}#L3)"], "k1"),
        ("", [f'[^k1]: "引文" — [标题]({LINK}#第3行)'], "k1"),
        ("", ['[^note1]: "引文" — [标题](' + LINK + "#L3)"], None),
        ("", ['[^k1]: "引文" — [标题](../../concepts/other.md#L3)'], "k1"),
    ],
)
def test_an_article_with_a_footnote_not_in_the_fixed_form_cannot_be_read(body, lines, key):
    error = refused(parse_article, article_text(f"{HOURS}[^k1]\n\n{body}", lines), DIR)

    assert (error.code, error.key) == ("invalid_citation", key)


def test_a_link_under_sources_that_does_not_lead_below_raw_cannot_be_read():
    text = article_text(
        f"{HOURS}[^k1]",
        [definition("k1", HOURS, "#L3")],
        sources_section=["wiki/concepts/overtime-rules.md"],
    )

    error = refused(parse_article, text, DIR)

    assert (error.code, error.key) == ("invalid_citation", None)


def test_an_article_whose_front_matter_cannot_be_read_is_not_read():
    text = article_text(f"{HOURS}[^k1]", [definition("k1", HOURS, "#L3")]).replace(
        'category: "reference"', "category: {kind: reference}", 1
    )

    with pytest.raises(FrontmatterError):
        parse_article(text, DIR)


@pytest.mark.parametrize(
    ("text", "lines"),
    [("一\n二\n", ("一", "二")), ("一\n二", ("一", "二")), ("一\n\n", ("一", "")), ("", ("",))],
)
def test_lines_are_split_at_line_feeds_and_a_last_one_starts_no_line(text, lines):
    assert split_lines(text) == lines


def test_a_quote_is_put_on_one_line():
    assert (
        clean_quote('  全职员工\n  每个  工作日\t工作八小时。"引文"  ')
        == "全职员工 每个 工作日 工作八小时。”引文”"
    )


@pytest.mark.parametrize(
    ("path", "resolved"),
    [
        ("raw/articles/x.md", "raw/articles/x.md"),
        ("../../raw/articles/x.md", "raw/articles/x.md"),
        ("./../../raw/articles/x.md", "raw/articles/x.md"),
        ("raw/articles/../notes/x.md", "raw/notes/x.md"),
    ],
)
def test_a_path_is_resolved_to_the_library(path, resolved):
    assert resolve_path(path, DIR) == resolved


def test_a_path_that_starts_with_raw_needs_no_article_directory():
    assert resolve_path("raw/notes/Meeting, Notes: 1.md", "") == "raw/notes/Meeting, Notes: 1.md"
    assert resolve_path("raw/x.md", None) == "raw/x.md"


@pytest.mark.parametrize(
    ("path", "article_dir"),
    [
        ("../../concepts/x.md", DIR),
        ("raw/../notes/x.md", DIR),
        ("../../raw/x.md", "topics/finance/references"),
        ("../../../raw/x.md", DIR),
        ("/raw/x.md", DIR),
        ("", DIR),
    ],
)
def test_a_path_that_does_not_lead_below_raw_is_refused(path, article_dir):
    error = refused(resolve_path, path, article_dir)

    assert (error.code, error.key) == ("invalid_citation", None)
