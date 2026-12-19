"""The front matter of the files of a library (LL-L4c): read and written as YAML.

Synthetic content only: no database, no service, no model, no file.
"""

from datetime import date

from lore_library import frontmatter

SAMPLE = """---
title: "考勤制度"
category: reference
sources: [raw/articles/2026-12-20-attendance.md]
created: 2026-12-20
tags: [hr, attendance]
summary: "全职员工的工作时间、请假和加班规定。"
---

# 考勤制度

第一行正文。
"""


def test_the_front_matter_and_the_body_are_read():
    data, body = frontmatter.parse(SAMPLE)
    assert data == {
        "title": "考勤制度",
        "category": "reference",
        "sources": ["raw/articles/2026-12-20-attendance.md"],
        "created": date(2026, 12, 20),
        "tags": ["hr", "attendance"],
        "summary": "全职员工的工作时间、请假和加班规定。",
    }
    assert body == "# 考勤制度\n\n第一行正文。\n"


def test_what_is_written_is_read_back_as_it_was():
    data = {
        "title": "考勤制度",
        "sources": ["raw/articles/2026-12-20-attendance.md", "raw/data/2026-12-20-records.csv"],
        "lore_line_count": 12,
        "lore_sha256": "0123456789abcdef",
        "summary": "x" * 300,
        "empty": [],
    }
    text = frontmatter.render(data, "第一行。\n第二行。")
    assert frontmatter.parse(text) == (data, "第一行。\n第二行。")
    assert text.startswith("---\n") and "\n---\n\n第一行。\n第二行。" in text
    assert "sources: [raw/articles/2026-12-20-attendance.md, raw/data/2026-12-20-records.csv]\n" in text
    assert f"summary: {'x' * 300}\n" in text  # a long value stays on one line
