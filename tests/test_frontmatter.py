"""Front matter (LL-L4c). Synthetic data only: no database, no service, no model."""

import pytest
import yaml
from llm_wiki_reader import parse_frontmatter_block

from lore_library import frontmatter
from lore_library.frontmatter import FrontmatterError

# ---- the main path -------------------------------------------------------------------


def test_split_separates_the_front_matter_from_the_body():
    text = '---\ntitle: "考勤制度"\ntags: ["hr"]\n---\n\n# 考勤制度\n\n正文。\n'

    # The empty line after the front matter separates it from the body: it is not the body's.
    assert frontmatter.split(text) == ('title: "考勤制度"\ntags: ["hr"]', "# 考勤制度\n\n正文。\n")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("---\ntitle: 考勤制度\n---\n正文\n", ("title: 考勤制度", "正文\n")),
        ("---\ntitle: 考勤制度\n---\n\n\n正文\n", ("title: 考勤制度", "\n正文\n")),
        ("---\ntitle: 考勤制度\n---\n\n", ("title: 考勤制度", "")),
        ("---\ntitle: 考勤制度\n---\n 正文\n", ("title: 考勤制度", " 正文\n")),
        ("---\n\n---\n正文\n", ("", "正文\n")),
    ],
)
def test_the_empty_line_after_the_front_matter_is_left_out_and_only_that_one(text, expected):
    # Without it the body starts with the next line all the same.
    assert frontmatter.split(text) == expected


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
    "text", ["- 考勤制度\n- 规定\n", "只是一段话\n", "title: 考勤制度\n- 规定\n", "a: [b\n"]
)
def test_a_front_matter_that_is_not_a_mapping_or_not_yaml_is_refused(text):
    assert refused(frontmatter.load, text)


def test_no_front_matter_loads_as_no_field():
    # What split gives for a file without front matter, and for one whose front matter is empty.
    assert frontmatter.load("") == {}
    assert frontmatter.load(frontmatter.split("# 考勤制度\n")[0]) == {}
    assert frontmatter.load(frontmatter.split("---\n---\n正文\n")[0]) == {}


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
    # The front matter goes first, then an empty line, then the body as it was.
    assert added == '---\ntitle: "考勤制度"\n---\n\n# 考勤制度\n'
    # A front matter that is there but empty gets the fields inside it.
    empty = frontmatter.replace("---\n---\n正文\n", {"title": "考勤制度"})

    assert empty == '---\ntitle: "考勤制度"\n---\n正文\n'


def changed_lines(before, after):
    """The numbers of the lines that differ between two texts, compared line by line as far as
    both go, and whether they have as many lines."""
    old, new = before.split("\n"), after.split("\n")

    return (
        [number for number, (a, b) in enumerate(zip(old, new, strict=False), start=1) if a != b],
        len(old) == len(new),
    )


def test_replace_keeps_the_value_and_the_place_of_a_field_written_another_way():
    # Written by hand or by llm-wiki, not by dump: its line is not touched, so it is in no diff.
    text = "---\ntitle: 考勤制度\ntags: [hr, attendance]\ncreated: 2026-12-20\n---\n\n正文\n"

    replaced = frontmatter.replace(text, {"created": "2026-12-21"})

    assert replaced == ('---\ntitle: 考勤制度\ntags: [hr, attendance]\ncreated: "2026-12-21"\n---\n\n正文\n')
    # Line by line, only the line that was named differs.
    assert changed_lines(text, replaced) == ([4], True)


HAND_WRITTEN = (
    "---\ntitle: 考勤制度\ntags: [hr, attendance]\nupdated: 2026-12-20\nconfidence: 'high'\n---\n\n正文\n"
)


def test_to_change_a_field_touches_its_line_only():
    # tags and confidence are written the way a hand writes them: they are not in the diff.
    changed = frontmatter.replace(HAND_WRITTEN, {"updated": "2026-12-21"})

    assert changed == (
        "---\ntitle: 考勤制度\ntags: [hr, attendance]\n"
        "updated: \"2026-12-21\"\nconfidence: 'high'\n---\n\n正文\n"
    )
    assert changed_lines(HAND_WRITTEN, changed) == ([4], True)


def test_to_take_away_a_field_touches_its_line_only():
    taken_away = frontmatter.replace(HAND_WRITTEN, {"confidence": None})

    assert taken_away == ("---\ntitle: 考勤制度\ntags: [hr, attendance]\nupdated: 2026-12-20\n---\n\n正文\n")
    old, new = HAND_WRITTEN.split("\n"), taken_away.split("\n")
    assert new == old[:4] + old[5:]


def test_a_field_that_is_not_there_is_added_at_the_end():
    added = frontmatter.replace(HAND_WRITTEN, {"sources": ["raw/articles/x.md"], "confidence": None})
    read = frontmatter.load(frontmatter.split(added)[0])

    assert added == (
        "---\ntitle: 考勤制度\ntags: [hr, attendance]\nupdated: 2026-12-20\n"
        'sources: ["raw/articles/x.md"]\n---\n\n正文\n'
    )
    assert list(read) == ["title", "tags", "updated", "sources"]
    assert read["sources"] == ["raw/articles/x.md"]


def test_a_field_written_over_several_lines_is_changed_as_a_whole_and_left_alone_otherwise():
    # A list one item per line, and one whose bracket closes on the next line.
    for list_lines in ("tags:\n  - hr\n  - attendance\n", "tags: [hr,\n  attendance]\n"):
        text = f"---\ntitle: 考勤制度\n{list_lines}confidence: high\n---\n\n正文\n"

        replaced = frontmatter.replace(text, {"confidence": "medium"})
        retagged = frontmatter.replace(text, {"tags": ["hr"]})
        retitled = frontmatter.replace(text, {"title": "新标题"})

        assert replaced == f'---\ntitle: 考勤制度\n{list_lines}confidence: "medium"\n---\n\n正文\n'
        assert retagged == '---\ntitle: 考勤制度\ntags: ["hr"]\nconfidence: high\n---\n\n正文\n'
        assert retitled == f'---\ntitle: "新标题"\n{list_lines}confidence: high\n---\n\n正文\n'
    # The same list when it is the last field of the front matter.
    last = "---\ntitle: 考勤制度\ntags:\n  - hr\n  - attendance\n---\n\n正文\n"

    assert frontmatter.replace(last, {"tags": None}) == "---\ntitle: 考勤制度\n---\n\n正文\n"
    assert frontmatter.replace(last, {"title": "新标题"}) == (
        '---\ntitle: "新标题"\ntags:\n  - hr\n  - attendance\n---\n\n正文\n'
    )
    assert frontmatter.replace(last, {"confidence": "high"}) == (
        '---\ntitle: 考勤制度\ntags:\n  - hr\n  - attendance\nconfidence: "high"\n---\n\n正文\n'
    )


@pytest.mark.parametrize("after", ["\n\n", "\n"])
def test_replace_leaves_the_empty_line_after_the_front_matter_as_it_is(after):
    text = f"---\ntitle: 考勤制度\n---{after}# 考勤制度\n"

    changed = frontmatter.replace(text, {"title": "新标题", "updated": "2026-12-21"})

    assert changed == f'---\ntitle: "新标题"\nupdated: "2026-12-21"\n---{after}# 考勤制度\n'


def test_a_front_matter_that_cannot_be_read_is_not_changed():
    assert refused(frontmatter.replace, "---\ntitle: {a: b}\n---\n正文\n", {"updated": "2026-12-21"})


def test_replace_takes_a_field_away_and_leaves_the_rest_and_the_body():
    text = '---\ntitle: "考勤制度"\nlore_needs_recompile: "true"\nconfidence: "high"\n---\n\n# 考勤制度\n'

    taken_away = frontmatter.replace(text, {"lore_needs_recompile": None})

    assert taken_away == '---\ntitle: "考勤制度"\nconfidence: "high"\n---\n\n# 考勤制度\n'
    assert frontmatter.split(taken_away)[1] == frontmatter.split(text)[1]
    assert list(frontmatter.load(frontmatter.split(taken_away)[0])) == ["title", "confidence"]


@pytest.mark.parametrize(
    "text",
    [
        '---\ntitle: "考勤制度"\n---\n\n正文\n',
        "---\ntitle: 考勤制度\n---\n正文\n",
        "---\n---\n正文\n",
        "# 正文\n",
        "",
    ],
)
def test_a_field_to_take_away_that_is_not_there_changes_nothing(text):
    assert frontmatter.replace(text, {"lore_needs_recompile": None}) == text
    assert frontmatter.replace(text, {}) == text


def test_a_key_written_twice_is_changed_in_its_last_line_and_taken_away_altogether():
    # load reads the last of the two, so that is the one that is changed.
    text = '---\ntitle: 旧\ntitle: "新"\nconfidence: "high"\n---\n\n正文\n'

    changed = frontmatter.replace(text, {"title": "更新"})
    taken_away = frontmatter.replace(text, {"title": None})

    assert changed == '---\ntitle: 旧\ntitle: "更新"\nconfidence: "high"\n---\n\n正文\n'
    assert frontmatter.load(frontmatter.split(changed)[0])["title"] == "更新"
    assert taken_away == '---\nconfidence: "high"\n---\n\n正文\n'


def test_lore_needs_recompile_is_read_as_a_string():
    assert frontmatter.load("lore_needs_recompile: true\n") == {"lore_needs_recompile": "true"}
    assert frontmatter.dump({"lore_needs_recompile": "true"}) == 'lore_needs_recompile: "true"'
    assert refused(frontmatter.dump, {"lore_needs_recompile": True})


# ---- lore_relations -------------------------------------------------------------------
# The one field below which a value may be a dict: one relation, whose values are strings.


RELATIONS_BLOCK = """lore_relations:
  - subject: "微软"
    subject_type: "organization"
    verb: "reports"
    object: "营业利润"
    object_type: "metric"
    value: "109433"
    unit: "百万美元"
    qualifier.报告期: "2024 财年"
    evidence: "k5,k6"
  - subject: "营业利润"
    verb: "is"
    object_type: "metric"
"""
RELATIONS = [
    {
        "subject": "微软",
        "subject_type": "organization",
        "verb": "reports",
        "object": "营业利润",
        "object_type": "metric",
        "value": "109433",
        "unit": "百万美元",
        "qualifier.报告期": "2024 财年",
        "evidence": "k5,k6",
    },
    {"subject": "营业利润", "verb": "is", "object_type": "metric"},
]
ONE_RELATION = RELATIONS_BLOCK.split('  - subject: "营业利润"')[0]  # the block with the first relation


def test_lore_relations_is_read_as_relations_of_strings_and_written_back_the_same_way():
    read = frontmatter.load(RELATIONS_BLOCK)

    assert read == {"lore_relations": RELATIONS}
    assert all(isinstance(text, str) for relation in read["lore_relations"] for text in relation.values())
    assert frontmatter.dump(read) == RELATIONS_BLOCK.rstrip("\n")
    assert frontmatter.dump({"lore_relations": RELATIONS[:1]}) + "\n" == ONE_RELATION
    assert frontmatter.dump({"lore_relations": []}) == "lore_relations: []"
    assert frontmatter.load("lore_relations: []\n") == {"lore_relations": []}


def test_the_block_of_lore_relations_is_among_the_other_fields_the_same_way_to_both_readers():
    text = f'title: "考勤制度"\n{RELATIONS_BLOCK}updated: "2026-12-20"\nconfidence: "high"\n'

    read = frontmatter.load(text)

    assert list(read) == ["title", "lore_relations", "updated", "confidence"]
    assert frontmatter.dump(read) == text.rstrip("\n")
    # llm-wiki reads the first line of each relation as an item of a list, and nothing of the
    # other lines. It does not fail, and the fields around the block read as in any other file.
    assert parse_frontmatter_block(text) == {
        "title": "考勤制度",
        "lore_relations": ['subject: "微软"', 'subject: "营业利润"'],
        "updated": "2026-12-20",
        "confidence": "high",
    }


@pytest.mark.parametrize(
    "text",
    [
        "lore_relations: {subject: 微软}\n",
        "lore_relations:\n  - subject: 微软\n  - 规定\n  - verb: reports\n",
        "lore_relations:\n  - subject: 微软\n    object:\n      name: 营业利润\n",
        "lore_relations:\n  - subject: [微软, 营业利润]\n",
    ],
)
def test_under_lore_relations_a_dict_must_be_an_item_of_the_list_and_hold_strings_only(text):
    assert refused(frontmatter.load, text)


@pytest.mark.parametrize(
    "value",
    [
        {"subject": "微软"},
        [{"subject": "微软"}, "verb"],
        [{"subject": "微软"}, {"verb": ["reports"]}],
        [{"subject": 1}],
        [{}],
    ],
)
def test_dump_refuses_what_is_not_a_relation_of_strings_under_lore_relations(value):
    assert refused(frontmatter.dump, {"lore_relations": value})


def test_the_block_of_lore_relations_is_changed_and_taken_away_as_a_whole():
    text = f'---\ntitle: "考勤制度"\n{RELATIONS_BLOCK}confidence: "high"\n---\n\n正文\n'
    kept = frontmatter.replace(text, {"title": "新标题"})

    changed = frontmatter.replace(text, {"lore_relations": RELATIONS[:1]})
    added = frontmatter.replace('---\ntitle: "考勤制度"\n---\n\n正文\n', {"lore_relations": RELATIONS[:1]})
    taken_away = frontmatter.replace(text, {"lore_relations": None})

    assert kept == f'---\ntitle: "新标题"\n{RELATIONS_BLOCK}confidence: "high"\n---\n\n正文\n'
    assert changed == f'---\ntitle: "考勤制度"\n{ONE_RELATION}confidence: "high"\n---\n\n正文\n'
    assert frontmatter.load(frontmatter.split(changed)[0]) == {
        "title": "考勤制度",
        "lore_relations": RELATIONS[:1],
        "confidence": "high",
    }
    assert added == f'---\ntitle: "考勤制度"\n{ONE_RELATION}---\n\n正文\n'
    assert taken_away == '---\ntitle: "考勤制度"\nconfidence: "high"\n---\n\n正文\n'


def test_a_key_written_twice_keeps_its_last_value():
    assert frontmatter.load("title: 旧\ntitle: 新\n") == {"title": "新"}
