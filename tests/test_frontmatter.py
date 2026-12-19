"""Front matter (LL-L4c). Synthetic data only: no database, no service, no model."""

import pytest
import yaml
from llm_wiki_reader import parse_frontmatter_block

from lore_library import frontmatter

# ---- the main path -------------------------------------------------------------------


def test_split_separates_the_front_matter_from_the_body():
    text = '---\ntitle: "考勤制度"\ntags: ["hr"]\n---\n\n# 考勤制度\n\n正文。\n'

    assert frontmatter.split(text) == ('title: "考勤制度"\ntags: ["hr"]', "\n# 考勤制度\n\n正文。\n")


def test_load_reads_every_scalar_as_a_string_and_keeps_the_order():
    fields = frontmatter.load(
        'title: 考勤制度\ncreated: 2026-12-20\nfreshness_threshold: 70\ntags: [hr, "attendance"]\n'
    )

    assert list(fields) == ["title", "created", "freshness_threshold", "tags"]
    assert fields == {
        "title": "考勤制度",
        "created": "2026-12-20",
        "freshness_threshold": "70",
        "tags": ["hr", "attendance"],
    }


def test_dump_writes_the_fixed_form_in_the_order_given():
    written = frontmatter.dump(
        {"title": "考勤制度", "tags": ["hr", "attendance"], "freshness_threshold": 70, "none": []}
    )

    assert written == 'title: "考勤制度"\ntags: ["hr", "attendance"]\nfreshness_threshold: 70\nnone: []'


def test_what_dump_writes_load_reads_back():
    fields = {
        "title": "考勤制度",
        "summary": "工作时间: 每日八小时",
        "tags": ["hr", "attendance"],
        "count": 3,
        "none": [],
    }

    assert frontmatter.load(frontmatter.dump(fields)) == {**fields, "count": "3"}


def test_replace_changes_one_field_and_leaves_the_others_and_their_order():
    text = '---\ntitle: "考勤制度"\nupdated: "2026-12-20"\nconfidence: "high"\n---\n\n# 考勤制度\n'

    replaced = frontmatter.replace(text, {"updated": "2026-12-21"})

    assert (
        replaced == '---\ntitle: "考勤制度"\nupdated: "2026-12-21"\nconfidence: "high"\n---\n\n# 考勤制度\n'
    )


# ---- the two readers -----------------------------------------------------------------
# The values with a double quote, a backslash or a line break are not given back as they were
# given: dump replaces those characters, because written any other way llm-wiki would read the
# escapes back. Both readers give back what dump wrote.


@pytest.mark.parametrize(
    ("value", "read"),
    [
        ("考勤制度 Attendance Rules", "考勤制度 Attendance Rules"),
        ("注意：这是'引用'的话，规定如下: 每日八小时", "注意：这是'引用'的话，规定如下: 每日八小时"),
        (["a, b: c", "北京, 中国: 一"], ["a, b: c", "北京, 中国: 一"]),
        ('他说"你好"', "他说”你好”"),
        ("C:\\Users\\name", "C:/Users/name"),
        ("第一行\n第二行", "第一行 第二行"),
    ],
)
def test_pyyaml_and_llm_wiki_read_back_what_dump_wrote(value, read):
    written = frontmatter.dump({"field": value})

    assert yaml.load(written, Loader=yaml.BaseLoader) == {"field": read}
    assert parse_frontmatter_block(written) == {"field": read}


def test_pyyaml_and_llm_wiki_read_a_whole_front_matter_the_same():
    written = frontmatter.dump(
        {
            "title": "考勤制度",
            "category": "reference",
            "sources": ["raw/articles/2026-12-20-attendance.md", "raw/notes/Meeting, Notes: 1.md"],
            "created": "2026-12-20",
            "tags": ["hr", "attendance"],
            "confidence": "high",
            "summary": "全职员工的工作时间、请假和加班规定: 每日'八小时'。",
            "freshness_threshold": 70,
        }
    )
    read = {
        "title": "考勤制度",
        "category": "reference",
        "sources": ["raw/articles/2026-12-20-attendance.md", "raw/notes/Meeting, Notes: 1.md"],
        "created": "2026-12-20",
        "tags": ["hr", "attendance"],
        "confidence": "high",
        "summary": "全职员工的工作时间、请假和加班规定: 每日'八小时'。",
        "freshness_threshold": "70",
    }

    assert yaml.load(written, Loader=yaml.BaseLoader) == read
    assert parse_frontmatter_block(written) == read
    assert list(parse_frontmatter_block(written)) == list(read)
