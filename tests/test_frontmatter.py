"""Front matter (LL-L4c). Synthetic data only: no database, no service, no model."""

import pytest
import yaml
from llm_wiki_reader import parse_frontmatter_block

from lore_library import frontmatter
from lore_library.frontmatter import FrontmatterError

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


# ---- the edges ------------------------------------------------------------------------


def refused(call, *args, **kwargs):
    """Call and give the FrontmatterError it raises, after making sure it raises one."""
    with pytest.raises(FrontmatterError) as raised:
        call(*args, **kwargs)
    return raised.value


def test_a_front_matter_of_more_than_64_kib_is_refused():
    short = "x" * (frontmatter.MAX_FRONTMATTER_BYTES - len('pad: ""'))
    exactly = frontmatter.dump({"pad": short})

    assert len(exactly.encode()) == frontmatter.MAX_FRONTMATTER_BYTES
    assert frontmatter.load(exactly) == {"pad": short}
    assert refused(frontmatter.load, exactly[:-1] + 'x"')


def test_the_size_of_a_front_matter_is_measured_in_bytes():
    # 22000 characters, 66000 bytes.
    assert refused(frontmatter.load, f'pad: "{"考" * 22000}"')


@pytest.mark.parametrize(
    "text", ["", "- 考勤制度\n- 规定\n", "只是一段话\n", "title: 考勤制度\n- 规定\n", "a: [b\n"]
)
def test_a_front_matter_that_is_not_a_mapping_or_not_yaml_is_refused(text):
    assert refused(frontmatter.load, text)


@pytest.mark.parametrize(
    "text",
    [
        "lore: {who: 考勤制度}\n",
        "list:\n  - 规定\n  - who: 考勤制度\n",
        "lore:\n  - who: 考勤制度\n",
        "count: 70\nmore:\n  - a: b\n",
    ],
)
def test_a_value_that_is_not_a_string_or_a_list_of_strings_is_refused(text):
    assert refused(frontmatter.load, text)


def test_a_field_left_empty_is_an_empty_string():
    assert frontmatter.load("empty:\nitems:\n  - 规定\n  -\n") == {"empty": "", "items": ["规定", ""]}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# 考勤制度\n\n正文。\n", ("", "# 考勤制度\n\n正文。\n")),
        ("", ("", "")),
        ("---\ntitle: 考勤制度\n", ("", "---\ntitle: 考勤制度\n")),
        ("---\ntitle: 考勤制度\n--- 正文\n", ("", "---\ntitle: 考勤制度\n--- 正文\n")),
        ("----\ntitle: 考勤制度\n----\n", ("", "----\ntitle: 考勤制度\n----\n")),
        ("\n---\ntitle: 考勤制度\n---\n", ("", "\n---\ntitle: 考勤制度\n---\n")),
        ("---\n---\n正文\n", ("", "正文\n")),
        ("---\ntitle: 考勤制度\n---", ("title: 考勤制度", "")),
    ],
)
def test_a_file_without_front_matter_or_whose_delimiters_are_not_alone_is_all_body(text, expected):
    assert frontmatter.split(text) == expected


def test_dump_replaces_what_cannot_be_written_between_quotes():
    written = frontmatter.dump({"field": '第一行\n第二 "行" \\ 结束'})

    assert written == 'field: "第一行 第二 ”行” / 结束"'


@pytest.mark.parametrize(
    "value",
    [1.5, True, None, {"a": "b"}, ["a", ["b"]], ["a", 1], [{"a": "b"}], [None]],
)
def test_dump_refuses_every_type_but_string_list_of_strings_and_int(value):
    assert refused(frontmatter.dump, {"field": value})


def test_dump_accepts_any_integer():
    assert frontmatter.dump({"a": 0, "b": -2, "c": 70}) == "a: 0\nb: -2\nc: 70"


def test_replace_adds_what_is_missing_at_the_end_and_gives_a_file_without_front_matter_one():
    replaced = frontmatter.replace(
        '---\ntitle: "考勤制度"\n---\n\n# 考勤制度\n', {"title": "新标题", "tags": ["hr"]}
    )
    added = frontmatter.replace("# 考勤制度\n", {"title": "考勤制度"})

    assert replaced == '---\ntitle: "新标题"\ntags: ["hr"]\n---\n\n# 考勤制度\n'
    assert added == '---\ntitle: "考勤制度"\n---\n# 考勤制度\n'


def test_replace_keeps_the_value_and_the_place_of_a_field_written_another_way():
    # Written by hand or by llm-wiki, not by dump: the value is kept, the form is the fixed one.
    text = "---\ntitle: 考勤制度\ntags: [hr, attendance]\ncreated: 2026-12-20\n---\n\n正文\n"

    replaced = frontmatter.replace(text, {"created": "2026-12-21"})

    assert (
        replaced == '---\ntitle: "考勤制度"\ntags: ["hr", "attendance"]\ncreated: "2026-12-21"\n---\n\n正文\n'
    )


def test_a_key_written_twice_keeps_its_last_value():
    assert frontmatter.load("title: 旧\ntitle: 新\n") == {"title": "新"}
