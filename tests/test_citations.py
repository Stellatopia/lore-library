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
    Citation,
    RawSource,
    check_citation,
    make_citation,
    parse_article,
    render_definition,
    verify_article,
)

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
    relative = posixpath.relpath(path, DIR) + lines
    if any(character in relative for character in " ()"):
        relative = f"<{relative}>"
    return f'[^{key}]: "{quote}" — [{title}]({relative})'


def article_text(body="", definitions=(), sources=None, sources_section=None):
    """The file of an article. ``sources`` is the field of the front matter and ``sources_section``
    is what ## Sources links to; both name ``RAW`` unless given."""
    sources = [RAW] if sources is None else sources
    sources_section = sources if sources_section is None else sources_section
    links = "\n".join(f"- [{TITLE}]({posixpath.relpath(path, DIR)}) — 说明" for path in sources_section)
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

    assert text == f"---\n{frontmatter.dump(article.frontmatter)}\n---\n{article.body}"
    assert article.dir == DIR
    assert article.frontmatter == {"title": TITLE, "category": "reference", "sources": [RAW]}
    assert article.citations == (
        Citation("k1", RAW, 5, 5, LEAVE),
        Citation("k2", RAW, 3, 4, f"{HOURS} 工作时间：上午九点到下午六点。"),
        Citation("k3", RAW, 6, 6, "加班时长的计算见"),
    )
    assert article.markers == ((8, "k2"), (10, "k1"), (12, "k3"))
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
    assert article.markers == ((8, "k1"),)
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
