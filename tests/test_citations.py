"""Citations of a Wiki article (LL-L4c): reading an article, rendering its definitions and checking
each citation and the whole article against raw sources.

Synthetic sources only: no database, no service, no model. The module opens no file; the tests
hand it the lines of a raw file and answer for it in ``load``.
"""

from datetime import date

from lore_library.citations import (
    Check,
    Citation,
    RawSource,
    SourceLink,
    body_sha256,
    parse_article,
    render_definition,
    verify_article,
)

RAW = "raw/articles/2026-12-20-attendance.md"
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
SEE_ALSO = "- [[overtime-rules|加班规定]] ([加班规定](../references/overtime-rules.md)) — 加班时长的计算"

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

[^k1]: "全职员工每个工作日工作八小时。" — [{TITLE}](../../{RAW}#L3)

## See Also

{SEE_ALSO}

## Sources

- [{TITLE}](../../{RAW}) — 工作时间的规定
"""


def raw(lines=RAW_LINES, **fields):
    """A raw source as it was ingested: its digest is the one of its lines."""
    return RawSource(RAW, tuple(lines), body_sha256(lines), "current", TITLE, **fields)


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
    assert article.citations == (Citation("k1", RAW, 3, 3, "全职员工每个工作日工作八小时。"),)
    assert article.see_also == (SEE_ALSO,)
    assert article.sources == (SourceLink(RAW, TITLE, "工作时间的规定"),)


def test_definitions_read_back_as_the_citations_they_were_rendered_from():
    """A Chinese quote, a quote that runs over two lines and a range of lines."""
    citations = (
        Citation("k1", RAW, 3, 3, "全职员工每个工作日工作八小时。"),
        Citation("k2", RAW, 3, 4, "每个工作日工作八小时。\n请假须提前三个工作日"),
        Citation("k3", RAW, 4, 5, "在系统里提交申请。加班时长按实际打卡时间计算"),
    )
    article = parse_article(written(citations))
    assert article.citations == (
        citations[0],
        Citation(
            "k2", RAW, 3, 4, "每个工作日工作八小时。请假须提前三个工作日"
        ),  # the lines are written joined
        citations[2],
    )
    assert [check.ok for check in verify_article(article, lambda path: raw())] == [True, True, True]
    assert render_definition(citations[2], TITLE, ARTICLE_DIR) == (
        f'[^k3]: "在系统里提交申请。加班时长按实际打卡时间计算" — [{TITLE}](../../{RAW}#L4-L5)'
    )


def test_every_citation_of_a_whole_article_is_checked():
    asked = []
    citation = Citation("k1", RAW, 3, 3, "全职员工每个工作日工作八小时。")
    source = RawSource(
        RAW, RAW_LINES, body_sha256(RAW_LINES), "current", TITLE, line_offset=8, page_of_line=lambda line: 1
    )
    checks = verify_article(parse_article(written([citation])), lambda path: asked.append(path) or source)
    assert checks == [Check(citation, True, None, 11, 1, "current")]
    assert asked == [RAW]
