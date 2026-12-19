"""The front matter of the files of a library (LL-L4c): read and written as YAML.

Synthetic content only: no database, no service, no model. No file is opened.
"""

from datetime import date

import pytest

from lore_library import frontmatter
from lore_library.frontmatter import MAX_BYTES, FrontmatterError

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


def test_the_body_starts_after_the_one_empty_line():
    _, body = frontmatter.parse("---\ntitle: 一\n---\n\n\n第一行正文。\n")
    assert body == "\n第一行正文。\n"  # a second empty line belongs to the body


@pytest.mark.parametrize(
    "text",
    [
        "# 没有文件头\n\n正文。\n",  # no front matter
        "---\ntitle: 未闭合\n\n# 正文\n",  # not closed
        "---\nsources: [raw/a.md\ntitle: 未闭合的列表\n---\n\n正文。\n",  # not valid YAML
        "---\n- 一项\n- 另一项\n---\n\n正文。\n",  # a list, not a mapping
        "---\n只是一段文字\n---\n\n正文。\n",
        "---\n---\n\n正文。\n",  # nothing in it
    ],
)
def test_a_front_matter_that_cannot_be_read_is_refused(text):
    with pytest.raises(FrontmatterError):
        frontmatter.parse(text)


def test_where_the_front_matter_stops_being_yaml_is_named():
    with pytest.raises(FrontmatterError) as refused:
        frontmatter.parse("---\ntitle: 一\nsources: [raw/a.md\n---\n\n正文。\n")
    assert "at line 2" in str(refused.value)


def test_a_front_matter_that_is_not_a_mapping_is_not_written():
    with pytest.raises(FrontmatterError, match="is not a mapping"):
        frontmatter.render(["not", "a", "mapping"])


def _file_with_summary_of(byte_length):
    """A file whose front matter, both delimiters included, is ``byte_length`` bytes."""
    fixed = len("---\nsummary: \n---\n")
    assert byte_length > fixed
    return f"---\nsummary: {'x' * (byte_length - fixed)}\n---\n\n正文。\n"


def test_a_front_matter_of_64_kib_is_read_and_one_byte_more_is_refused():
    assert "summary" in frontmatter.parse(_file_with_summary_of(MAX_BYTES))[0]
    with pytest.raises(FrontmatterError, match="over 65536 bytes"):
        frontmatter.parse(_file_with_summary_of(MAX_BYTES + 1))


def test_the_size_of_a_front_matter_is_counted_in_bytes():
    """33000 Chinese characters are under the limit as characters and over it as bytes."""
    text = "---\nsummary: " + "字" * 33000 + "\n---\n\n正文。\n"
    assert len(text) < MAX_BYTES
    with pytest.raises(FrontmatterError):
        frontmatter.parse(text)


def test_a_front_matter_over_64_kib_is_not_written():
    with pytest.raises(FrontmatterError, match="over 65536 bytes"):
        frontmatter.render({"summary": "x" * MAX_BYTES})
