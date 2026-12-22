"""A library laid out the way llm-wiki lays out a wiki (LL-L2a, LL-L2c-1): its files, its raw files
and ``apply``.

The tests use real Git in temporary directories outside every repository: no database, no service.
``sync`` is in ``test_library_sync.py``, a write that does not end in ``test_library_recovery.py``,
the refusals of links and of other repositories in ``test_library_guards.py``, the indexes in
``test_library_index.py``.
"""

import json
import os
import shutil
from datetime import datetime

import pytest
from library_files import DAY, changed_in, hand, loose, manifest_of, names, objects, stored, tracked
from library_tools import clock, git, sha256, state

from lore_library import citations, frontmatter, library_disk
from lore_library.library_disk import (
    LORE,
    RAW_TYPES,
    WIKI,
    WIKI_DIRECTORIES,
    DiskLibrary,
    _chain,
    _directory,
    raw_file,
)
from lore_library.library_git import LibraryError

FIRST = b"first line\nsecond line\n"
SETTINGS = [".obsidian/app.json", ".obsidian/appearance.json", ".obsidian/graph.json"]
FILES = sorted(  # every file a new library holds
    [
        ".gitignore",
        "README.md",
        "_index.md",
        "config.md",
        "log.md",
        "schema.md",
        "output/_index.md",
        "raw/_index.md",
        "wiki/_index.md",
        *SETTINGS,
        *[f"raw/{kind}/_index.md" for kind in RAW_TYPES],
        *[f"wiki/{kind}/_index.md" for kind in WIKI_DIRECTORIES],
    ]
)
SETTINGS_OF_LLM_WIKI = {
    # What the init of llm-wiki tells its agent to write below .obsidian/ (d60674f,
    # claude-plugin/commands/wiki.md, lines 47 to 78)
    ".obsidian/app.json": """{
  "showFrontmatter": true,
  "alwaysUpdateLinks": true,
  "newLinkFormat": "relative",
  "useMarkdownLinks": false
}
""",
    ".obsidian/appearance.json": """{
  "accentColor": ""
}
""",
    ".obsidian/graph.json": """{
  "collapse-filter": false,
  "search": "",
  "showTags": true,
  "showAttachments": false,
  "showOrphans": true,
  "collapse-color-groups": false,
  "collapse-display": false,
  "showArrow": true,
  "textFadeMultiplier": 0,
  "nodeSizeMultiplier": 1,
  "lineSizeMultiplier": 1
}
""",
}

EMPTY_DIRECTORIES = [
    "inbox/.processed",
    "lore",
    ".lore",
]  # Git keeps no empty directory: they are not in FILES
RULES = {  # the front matter of ``rules.md`` as it is stored
    "title": "Rules",
    "source": "upload:Rules.md",
    "type": "articles",
    "ingested": "2026-12-20",
    "tags": ["upload"],
    "summary": "first line",
    "lore_filename": "Rules.md",
    "lore_format": "md",
    "lore_sha256": sha256(FIRST),
    "lore_body_sha256": sha256(FIRST),
    "lore_line_count": "2",
    "lore_status": "current",
}


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(
        tmp_path / "notes", name="notes", title="考勤制度", description="考勤和休假制度", clock=clock()
    )
    try:
        yield library
    finally:
        library.close()


def failing(library, monkeypatch, command, reason="git-failed"):
    """Let the Git command ``command`` fail with ``reason``; every other command runs as it is."""
    original = library.git.command

    def failing_command(arguments, instant=None, check=True):
        if arguments[0] == command:
            raise LibraryError(reason, "injected failure")
        return original(arguments, instant, check)

    monkeypatch.setattr(library.git, "command", failing_command)


def plain(path="raw/articles/2026-12-20-plain.md"):
    """A raw file stored by llm-wiki: it has no ``lore_`` field."""
    return path, b'---\ntitle: "Plain"\ntype: "articles"\n---\n\nplain body\nmore\n'


# ---- create and open -----------------------------------------------------------------------


def test_create_lays_out_the_library_and_makes_one_commit(library):
    path = library.path
    entries = [
        str(entry.relative_to(path))
        for entry in path.rglob("*")
        if ".git" not in entry.relative_to(path).parts
    ]
    assert sorted(name for name in entries if (path / name).is_dir()) == sorted(
        [
            ".lore",
            ".obsidian",
            "inbox",
            "inbox/.processed",
            "lore",
            "output",
            "raw",
            "wiki",
            *[f"raw/{kind}" for kind in RAW_TYPES],
            *[f"wiki/{kind}" for kind in WIKI_DIRECTORIES],
        ]
    )
    assert sorted(name for name in entries if (path / name).is_file()) == FILES  # each file is committed
    assert (path / ".gitignore").read_bytes() == (
        b".lore/\n.DS_Store\n.obsidian/*\n!.obsidian/app.json\n!.obsidian/appearance.json\n!.obsidian/graph.json\n"
    )
    assert git("config", "--local", "--get", "maintenance.auto", cwd=path).strip() == "false"
    assert git("config", "--local", "--get", "gc.auto", cwd=path).strip() == "0"
    assert library.revision() == 1 and git("status", "--porcelain", cwd=path) == ""
    assert library.history() == [
        {
            "commit": git("rev-parse", "HEAD", cwd=path).strip(),
            "time": "2026-12-19T08:00:00Z",
            "operation": "init",
            "summary": "notes",
        }
    ]
    assert git("log", "-1", "--format=%B", cwd=path).startswith(
        "init: notes\n\nLoreLibrary-Write: "
    )  # the commit names the library; the line of log.md says that the wiki was initialized
    assert (path / "log.md").read_text(encoding="utf-8") == (
        "# Wiki Activity Log\n\n## [2026-12-20] init | Wiki initialized\n"
    )
    assert (path / "config.md").read_bytes() == (
        '---\ntitle: "考勤制度"\ndescription: "考勤和休假制度"\ncreated: "2026-12-20"\n'
        f'wiki_id: "{library.config()["wiki_id"]}"\n---\n\n# Wiki Configuration\n\n'
        "## Scope\n\n待 Kover 补充。\n\n"
        "## Conventions\n\n- `lore/` 目录和文件头里以 `lore_` 开头的字段由 LoreLibrary 维护，不要手改。\n"
        "- `_index.md` 由 LoreLibrary 生成，改了会被下一次写入覆盖。\n"
    ).encode()
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        assert reopened.revision() == 1 and reopened.sources() == [] and reopened.articles() == []
        assert reopened.log() == [
            {"date": "2026-12-20", "operation": "init", "description": "Wiki initialized", "previous": None}
        ]
    finally:
        reopened.close()


def test_the_settings_of_obsidian_are_what_llm_wiki_init_writes(library):
    for setting, text in SETTINGS_OF_LLM_WIKI.items():
        assert (library.path / setting).read_bytes() == text.encode(), setting
    assert sorted(SETTINGS_OF_LLM_WIKI) == SETTINGS
    for text in SETTINGS_OF_LLM_WIKI.values():
        json.loads(text)  # each is a settings file Obsidian reads


def test_the_schema_says_how_relations_are_written(library):
    schema = (library.path / "schema.md").read_text(encoding="utf-8")
    assert schema.startswith('---\ntitle: "考勤制度 Topic Guide"\nschema_state: advisory\n')  # the title
    assert "# 考勤制度 Topic Guide\n" in schema  # of config.md, where llm-wiki takes the name of a topic
    assert "## LoreLibrary Relations" in schema
    for word in ("organization", "person", "policy", "contradicts", "supersedes"):
        assert f"`{word}`:" in schema


def test_the_starting_schema_takes_the_title_from_config_md_as_llm_wiki_takes_it(tmp_path, monkeypatch):
    """``topic_title`` of llm-wiki: the title of ``config.md`` when the file is there, as it is
    spelled; the name of the directory, hyphens turned to spaces and capitalized, only when the
    title is that name."""
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    for title, guide in (("旧制度", "旧制度 Topic Guide"), ("Old Rules", "Old Rules Topic Guide")):
        library = DiskLibrary.create(tmp_path / "old-rules", name="old-rules", title=title, clock=clock())
        try:
            schema = (library.path / "schema.md").read_text(encoding="utf-8")
            assert f'title: "{guide}"\n' in schema and f"\n# {guide}\n" in schema
            assert library.config()["title"] == title  # the title is written as Kover gave it
        finally:
            library.close()
        shutil.rmtree(library.path)


# ``default_schema_text`` of llm-wiki d60674f for a topic named ``notes`` made on 2026-12-20,
# copied from ``scripts/llm-wiki`` of that commit. A line longer than the page is two literals.
SCHEMA_OF_LLM_WIKI = "\n".join(
    [
        "---",
        'title: "Notes Topic Guide"',
        "schema_state: advisory",
        "created: 2026-12-20",
        "updated: 2026-12-20",
        "summary: "
        '"Human-owned topic guide for local vocabulary, relationships, source boundaries, and conventions."',
        "---",
        "",
        "# Notes Topic Guide",
        "",
        "> This is not a database schema and it does not make existing wiki content invalid.",
        "> It is a human-owned guide for local vocabulary, relationships, source boundaries, "
        "and conventions.",
        "> The librarian may propose improvements, but agents should not rewrite this file "
        "without explicit approval.",
        "",
        "## State",
        "",
        "- `schema_state`: `advisory`",
        "- `advisory` means suggestions only.",
        "- Keep this advisory until the librarian's topic-guide suggestions are consistently low-noise.",
        "- `strict` is an advanced, explicit opt-in; it still never permits automatic content rewrites.",
        "",
        "## Entity Types",
        "",
        "| Type | Meaning |",
        "|------|---------|",
        "| `concept` | Bounded idea or mechanism compiled under `wiki/concepts/`. |",
        "| `topic` | Broad theme or playbook compiled under `wiki/topics/`. |",
        "| `reference` | Curated list, map, standard, or lookup page under `wiki/references/`. |",
        "| `source` | Raw evidence under `raw/`; factual claims should trace back here. |",
        "| `artifact` | Generated output, project file, inventory record, or dataset manifest. |",
        "",
        "## Relationship Verbs",
        "",
        "- `cites`: article or output cites a raw source.",
        "- `supports`: source or article supports a claim, plan, or decision.",
        "- `contradicts`: source or article conflicts with another claim.",
        "- `supersedes`: newer article/output replaces an older one.",
        "- `depends-on`: artifact or workflow relies on another artifact.",
        "- `implements`: code, output, or project implements a plan.",
        "- `relates-to`: weak relationship used when a stronger verb is not yet justified.",
        "",
        "## Source Conventions",
        "",
        "- Keep raw sources immutable under `raw/`.",
        "- Compile durable synthesis under `wiki/` with explicit `sources:` frontmatter.",
        "- Keep generated deliverables under `output/`.",
        "- Use inventory for durable tracking state, not factual evidence.",
        "- Use dataset manifests for large, mutable, binary, remote, or query-oriented data.",
        "",
        "## Compile Guidance",
        "",
        "<!-- Record only topic-specific rules that improve article planning. -->",
        "<!-- Examples: one article per mechanism; keep X separate from Y; refer Z claims to "
        "another topic. -->",
        "- Shape article cardinality, boundaries, and scope here when this topic needs rules "
        "beyond the global defaults.",
        "- This guidance does not redefine global categories or frontmatter and does not exempt "
        "raw sources from C6 coverage.",
        "- In advisory mode, compilation explains deliberate deviations; in strict mode, it "
        "requests confirmation before writing them.",
        "",
        "## Adoption Notes",
        "",
        "- Existing articles do not need immediate rewrites to adopt this guide.",
        "- Librarian topic-guide scans should propose changes in `output/schema-proposal-*.md`.",
        "- Promote only the small conventions that fit this topic; delete unused starter rows.",
        "- Prefer staying advisory unless the human explicitly wants stricter convention warnings.",
        "",
    ]
)


def template_of(title):
    """``default_schema_text`` of llm-wiki for a topic whose title is ``title``, made on 2026-12-20."""
    return SCHEMA_OF_LLM_WIKI.replace("Notes Topic Guide", f"{title} Topic Guide")


def test_the_starting_schema_is_the_template_of_llm_wiki(tmp_path, monkeypatch):
    """A library whose title is its name, spelled as llm-wiki spells the name of a directory."""
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", title="Notes", clock=clock())
    try:
        schema = (library.path / "schema.md").read_text(encoding="utf-8")
    finally:
        library.close()
    template, section = schema.split("## LoreLibrary Relations", 1)
    assert template.rstrip("\n") == SCHEMA_OF_LLM_WIKI.rstrip("\n") and section


def test_the_starting_schema_names_the_topic_after_a_title_of_its_own(library):
    """The title Kover gave is not the name of the directory: the template follows the title, both
    where it names the topic."""
    schema = (library.path / "schema.md").read_text(encoding="utf-8")
    template, section = schema.split("## LoreLibrary Relations", 1)
    assert template.rstrip("\n") == template_of("考勤制度").rstrip("\n") and section


def test_the_index_of_output_is_what_llm_wiki_renders_for_a_library_without_artifacts(library):
    """Written once, when the library is made: nothing is written below ``output/`` in this phase."""
    assert (library.path / "output/_index.md").read_bytes() == (
        b"# Output Artifacts\n\n## Outputs\n\n| Output | Type | Date |\n|--------|------|------|\n"
    )


def test_the_name_of_a_library(tmp_path):
    for name in ("Notes", "notes_", "笔记", "hub", ".notes", "-notes", "a" * 41, ""):
        with pytest.raises(LibraryError) as refused:
            DiskLibrary.create(tmp_path / "x", name=name, clock=clock())
        assert refused.value.reason == "invalid-library"
    assert not (tmp_path / "x").exists()
    DiskLibrary.create(tmp_path / ("a" * 40), name="a" * 40, clock=clock()).close()


def test_a_library_whose_identity_is_malformed_is_not_opened(tmp_path):
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    good = library.config()["wiki_id"]
    library.close()
    config = tmp_path / "notes" / "config.md"
    original = config.read_bytes()
    for written in ("short", "_abcdef12", ""):  # too short, does not start with a letter or digit, empty
        config.write_bytes(original.replace(f'wiki_id: "{good}"'.encode(), f'wiki_id: "{written}"'.encode()))
        with pytest.raises(LibraryError) as refused:
            DiskLibrary.open(tmp_path / "notes")
        assert refused.value.reason == "not-a-library"
    config.write_bytes(original)
    DiskLibrary.open(tmp_path / "notes").close()


def test_create_refuses_a_path_that_exists(tmp_path):
    path = tmp_path / "notes"
    path.mkdir()
    (path / "keep").write_text("kept", encoding="utf-8")
    with pytest.raises(LibraryError) as refused:
        DiskLibrary.create(path, name="notes", clock=clock())
    assert refused.value.reason == "library-not-created"
    assert names(path) == ["keep"]


def test_every_date_comes_from_today(tmp_path, monkeypatch):
    from lore_library import clock as calendar

    assert calendar.today() == datetime.now().astimezone().date()  # the day of this machine
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        assert library.config()["created"] == "2026-12-20"
        assert library.log()[0]["date"] == "2026-12-20"
        path = stored(library, "rules.md", FIRST)
        assert path == "raw/articles/2026-12-20-rules.md" and library.sources()[0]["ingested"] == "2026-12-20"
        assert "Last updated: 2026-12-20" in (library.path / "raw/articles/_index.md").read_text(
            encoding="utf-8"
        )
    finally:
        library.close()


# ---- raw files -----------------------------------------------------------------------------


def test_the_raw_file_of_a_text_upload_is_the_upload_behind_its_front_matter(library):
    path = stored(library, "Rules.md", FIRST)
    file = (library.path / path).read_bytes()
    assert file.endswith(b"\n---\n\n" + FIRST)  # the body is the upload, byte for byte
    assert library.sources() == [
        {
            "path": path,
            "source_id": sha256(FIRST),
            "title": "Rules",
            "type": "articles",
            "filename": "Rules.md",
            "format": "md",
            "ingested": "2026-12-20",
            "status": "current",
            "line_count": 2,
            "byte_size": len(file),
            "line_offset": 15,
            "content_sha256": sha256(FIRST),
            "stored_sha256": sha256(FIRST),
            "frontmatter": RULES,
        }
    ]
    assert file.count(b"lore_supersedes") == file.count(b"lore_valid_from") == file.count(b"lore_reason") == 0
    assert library.source(sha256(FIRST)) == FIRST
    assert library.lines(sha256(FIRST), 1, 2) == ["first line", "second line"]
    assert library.lines(sha256(FIRST), 2, 2) == ["second line"]


def test_the_raw_file_of_a_pdf_holds_the_extracted_text_and_its_own_fields():
    original = b"%PDF-1.4 not really a PDF"
    text = b"## Page 1\nfirst line of page one\n## Page 2\n"
    path, content = raw_file(
        "Annual Report.pdf",
        original,
        ingested=DAY,
        body=text,
        more={
            "content_format": "text",
            "page_count": 2,
            "extraction_tool": "pypdf",
            "extraction_status": "ok",
        },
    )
    assert path == "raw/papers/2026-12-20-annual-report.md"
    assert content.endswith(b"\n---\n\n" + text)
    head = content.split(b"\n---\n")[0].decode()
    assert 'title: "Annual Report"' in head
    assert 'source: "upload:Annual Report.pdf"' in head
    assert 'type: "papers"' in head and 'summary: "first line of page one"' in head
    assert f'lore_sha256: "{sha256(original)}"' in head  # the id of the source is the digest of the upload
    assert f'lore_body_sha256: "{sha256(text)}"' in head and "lore_line_count: 3" in head
    assert head.endswith(
        'content_format: "text"\npage_count: 2\nextraction_tool: "pypdf"\nextraction_status: "ok"'
    )


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("考勤制度.md", "2026-12-20-source-{digest}.md"),  # nothing but Chinese: the digest of the upload
        (
            "My Report  (v2)!!Final.md",
            "2026-12-20-my-report-v2-final.md",
        ),  # hyphens run together, none at the ends
        ("--Leading--and--trailing--.md", "2026-12-20-leading-and-trailing.md"),
        ("a" * 80 + ".md", "2026-12-20-" + "a" * 46 + ".md"),  # the whole name keeps within 60 characters
    ],
)
def test_the_name_of_a_raw_file(filename, expected):
    path, _ = raw_file(filename, b"x\n", ingested=DAY)
    name = path.rsplit("/", 1)[-1]
    assert name == expected.format(digest=sha256(b"x\n")[:10]) and len(name) <= 60


def test_a_name_that_is_taken_gets_a_number():
    first, _ = raw_file("rules.md", b"one\n", ingested=DAY)
    second, _ = raw_file("rules.md", b"two\n", ingested=DAY, taken=["2026-12-20-rules.md"])
    third, _ = raw_file(
        "rules.md", b"three\n", ingested=DAY, taken=["2026-12-20-rules.md", "2026-12-20-rules-2.md"]
    )
    assert [path.rsplit("/", 1)[-1] for path in (first, second, third)] == [
        "2026-12-20-rules.md",
        "2026-12-20-rules-2.md",
        "2026-12-20-rules-3.md",
    ]
    long, _ = raw_file("l" * 80 + ".md", b"x\n", ingested=DAY, taken=["2026-12-20-" + "l" * 46 + ".md"])
    assert long.endswith("-2.md") and len(long.rsplit("/", 1)[-1]) == 60


@pytest.mark.parametrize(
    "filename, data, kind",
    [
        ("rules.txt", b"x\n", None),
        ("rules", b"x\n", None),
        ("rules.md", "text", None),
        ("rules.md", b"x\n", "theses"),
    ],
)
def test_what_cannot_be_a_raw_file_is_refused(filename, data, kind):
    with pytest.raises(ValueError):
        raw_file(filename, data, ingested=DAY, kind=kind)
    assert (
        raw_file("plan.csv", b"a\n", ingested=DAY, kind="papers")[0] == "raw/papers/2026-12-20-plan.md"
    )  # by choice


def test_the_summary_skips_headings_and_the_front_matter_of_the_upload():
    upload = b"---\ntitle: theirs\n---\n\n# Heading\n\n  the first line that says something  \nmore\n"
    content = raw_file("rules.md", upload, ingested=DAY)[1]
    assert b'summary: "the first line that says something"\n' in content
    assert b'summary: "a,b"\n' in raw_file("Rules.csv", b"a,b\n1,2\n", ingested=DAY)[1]
    assert (
        b'summary: "Rules"\n' in raw_file("Rules.csv", b"\n\n", ingested=DAY)[1]
    )  # nothing to say: the title
    pages = raw_file("Rules.pdf", b"## Page 1\n## Page 2\n", ingested=DAY)[1]
    assert b'summary: "Rules"\n' in pages  # the page headings of a PDF are passed over too
    assert ('summary: "' + "x" * 200 + '"\n').encode() in raw_file(
        "long.md", b"x" * 300 + b"\n", ingested=DAY
    )[1]


@pytest.mark.parametrize("ending", [b"\n", b""])  # a line feed at the end does not start another line
def test_lines_are_counted_from_the_first_line_of_the_body(library, ending):
    data = b"first line\nsecond line" + ending
    path = stored(library, "rules.md", data)
    record = library.sources()[0]
    assert record["line_count"] == 2 and record["line_offset"] == 15  # 14 lines of front matter, 1 empty line
    assert library.lines(record["source_id"], 1, 2) == ["first line", "second line"]
    # The line in an editor is the line of the body plus the lines of the front matter and its empty line.
    spelled = (library.path / path).read_text(encoding="utf-8").split("\n")
    assert spelled[15] == "first line" and spelled[16] == "second line"
    check = citations.check_citation(
        citations.Citation("k1", path, 1, 2, "second line"), library.raw_source(path)
    )
    assert check.ok and (check.file_line_start, check.file_line_end) == (16, 17)


def test_a_raw_file_without_lore_fields_is_read_and_left_alone(library):
    path, content = plain()
    library.apply({path: content}, "ingest", path)
    before = (library.path / path).read_bytes()
    record = library.sources()[0]
    assert record["source_id"] == record["content_sha256"] == sha256(b"plain body\nmore\n")
    assert record["status"] == "current" and record["line_count"] == 2 and record["stored_sha256"] is None
    assert library.source(record["source_id"]) == b"plain body\nmore\n"
    assert library.lines(record["source_id"], 2, 2) == ["more"]
    # Rule 5 of a citation is gone over for it as well: no digest of the body as it was stored exists.
    check = citations.check_citation(
        citations.Citation("k1", path, 1, 1, "plain body"), library.raw_source(path)
    )
    assert check.ok and check.file_line_start == 6  # 4 lines of front matter, then the empty line
    assert (library.path / path).read_bytes() == before  # only read: not one byte changed
    assert git("status", "--porcelain", cwd=library.path) == ""


BROKEN = b"extra:\n  a: b\n"  # a field whose value is a mapping: frontmatter.load reads none of the file


@pytest.mark.parametrize("stored_by", ["LoreLibrary", "llm-wiki"])
def test_a_raw_file_that_cannot_be_read_costs_only_its_own_place_in_the_list(library, stored_by):
    """Of two raw files, the one whose front matter cannot be read is left out of the list, and its
    path is handed back; read on its own it is refused, by the id it was stored with. The other is
    listed and read as usual."""
    good = stored(library, "rules.md", FIRST)
    grown = b""
    if stored_by == "LoreLibrary":  # its id is the lore_sha256 of its front matter, read from the line
        broken, identity = stored(library, "other.md", b"other\n"), sha256(b"other\n")
        grown = b"one more line\n"  # the body grows: its digest is no longer the id of the file
    else:  # a file stored the way llm-wiki stores one: its id is the digest of its body
        broken = "raw/articles/2026-12-20-plain.md"
        library.apply({broken: plain(broken)[1]}, "ingest", broken)
        identity = sha256(b"plain body\nmore\n")
    whole = (library.path / broken).read_bytes()
    opening, rest = whole.split(b"\n---\n\n", 1)  # what the file says about itself, and its body
    hand(library, broken, opening + b"\n" + BROKEN + b"---\n\n" + rest + grown)
    unreadable = []
    records = library.sources(unreadable=unreadable)
    assert [record["path"] for record in records] == [good]
    assert records[0]["source_id"] == sha256(FIRST) and records[0]["line_count"] == 2
    assert unreadable == [broken]
    assert library.sources() == records  # without a list to hand the path back: the same records
    for read in (
        lambda: library.raw_source(broken),
        lambda: library.source(identity),
        lambda: library.lines(identity, 1, 1),
    ):
        with pytest.raises(LibraryError) as refused:
            read()
        assert str(refused.value) == f"invalid-source-file: {broken}"
    assert library.source(sha256(FIRST)) == FIRST and library.lines(sha256(FIRST), 2, 2) == ["second line"]
    with pytest.raises(LibraryError) as absent:  # an id that no file has is still a file that is not there
        library.source(sha256(b"nowhere\n"))
    assert absent.value.reason == "source-not-found"
    assert (library.path / broken).read_bytes().startswith(opening + b"\n" + BROKEN)  # only read


def test_a_source_that_is_not_there_is_not_found(library):
    for missing in (sha256(FIRST), "../outside", ""):
        with pytest.raises(LibraryError) as refused:
            library.source(missing)
        assert refused.value.reason == "source-not-found"


def test_articles_are_read_from_their_directories(library):
    rules = '---\ntitle: "Rules"\ncategory: "concept"\n---\n\n# Rules\n\nText.\n'
    use = '---\ntitle: "Use"\ncategory: "topic"\n---\n\n# Use\n\nText.\n'
    library.apply(
        {"wiki/concepts/rules.md": rules.encode(), "wiki/topics/use.md": use.encode()}, "compile", "x"
    )
    assert library.articles() == [
        {
            "path": "wiki/concepts/rules.md",
            "slug": "rules",
            "category": "concepts",
            "title": "Rules",
            "frontmatter": {"title": "Rules", "category": "concept"},
            "body_sha256": sha256(b"# Rules\n\nText.\n"),
            "body_start_line": 6,
        },
        {
            "path": "wiki/topics/use.md",
            "slug": "use",
            "category": "topics",
            "title": "Use",
            "frontmatter": {"title": "Use", "category": "topic"},
            "body_sha256": sha256(b"# Use\n\nText.\n"),
            "body_start_line": 6,
        },
    ]
    assert library.article("wiki/concepts/rules.md") == "# Rules\n\nText.\n"
    for missing in ("wiki/concepts/none.md", "wiki/../config.md", "raw/articles/x.md", "../notes/config.md"):
        with pytest.raises(LibraryError) as refused:
            library.article(missing)
        assert refused.value.reason == "article-not-found"


# ---- apply ------------------------------------------------------------------------------

INDEXES = [  # the indexes the write of ``test_apply_is_one_commit`` makes outdated
    "_index.md",
    "log.md",
    "raw/_index.md",
    "raw/articles/_index.md",
    "raw/data/_index.md",
    "raw/notes/_index.md",
    "wiki/_index.md",
    "wiki/concepts/_index.md",
]
ADDED = [
    "raw/notes/2026-12-20-n.md",
    "wiki/concepts/rules.md",
]  # and their indexes, written for the first time
SUMMARY = "2 sources -> 1 new, 0 updated, 0 not accepted"


def test_apply_is_one_commit_that_leaves_a_clean_tree(library, monkeypatch):
    first = stored(library, "rules.md", FIRST)
    second = stored(library, "plan.csv", b"a,b\n1,2\n")
    head, revision = library.history()[0]["commit"], library.revision()
    seen, command = {}, library.git.command

    def reading(arguments, instant=None, check=True):  # the manifest, as it stands while the commit is made
        if arguments[0] == "commit":
            seen.update(manifest_of(library))
        return command(arguments, instant, check)

    monkeypatch.setattr(library.git, "command", reading)
    article, note = b'---\ntitle: "Rules"\n---\n\nbody\n', b"note\n"
    assert library.apply(
        {
            first: b"changed\n",
            "wiki/concepts/rules.md": article,
            "raw/notes/2026-12-20-n.md": note,
            second: None,
        },
        "compile",
        SUMMARY,
    ) == (revision + 1, git("rev-parse", "HEAD", cwd=library.path).strip())
    path = library.path
    assert git("status", "--porcelain", cwd=path) == "" and names(path / ".lore") == []
    assert not (path / second).exists() and (path / first).read_bytes() == b"changed\n"
    # Only the paths of the write are committed; two of the indexes say what they said before.
    same = {"raw/_index.md", "wiki/_index.md"}
    assert sorted(changed_in(library)) == sorted((set(INDEXES) - same) | {first, second, *ADDED})
    assert git("log", "-1", "--format=%B", cwd=path).rstrip("\n") == (
        f"compile: {SUMMARY}\n\nLoreLibrary-Write: {seen['id']}"
    )
    assert seen["operation"] == "compile" and seen["head"] == head
    assert seen["new"] == sorted([*INDEXES, first, second, *ADDED])
    assert seen["backup"] == sorted(set(seen["new"]) - set(ADDED))  # all but the two new files
    assert seen["staged"] == {
        first: sha256(b"changed\n"),
        "wiki/concepts/rules.md": sha256(article),
        "raw/notes/2026-12-20-n.md": sha256(note),
    }
    log = (path / "log.md").read_bytes()
    assert log.endswith(f"## [2026-12-20] compile | {SUMMARY}; previous {head}\n".encode())
    assert tracked(library)["log.md"] == log  # written before the commit, and part of it
    assert library.log()[-1] == {
        "date": "2026-12-20",
        "operation": "compile",
        "description": SUMMARY,
        "previous": head,
    }
    assert library.sources()[0]["path"] == first and library.articles()[0]["path"] == "wiki/concepts/rules.md"
    reopened = DiskLibrary.open(path, clock=clock())
    try:
        assert reopened.revision() == revision + 1
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "path",
    [
        "log.md",
        "raw/_index.md",
        "wiki/concepts/_index.md",
        ".lore/manifest.json",
        "raw/../config.md",
        "..",
        "inbox/x.md",
        ".git/config",
        "raw//x.md",
        "config.md/x.md",
    ],
)
def test_apply_does_not_take_a_path_it_writes_itself_or_one_outside_the_library(library, path):
    before = state(library.path)
    with pytest.raises(ValueError):
        library.apply({path: b"x\n"}, "ingest", "x")
    assert state(library.path) == before


def test_apply_takes_a_file_below_an_area_or_one_of_the_three_files_of_the_root(library):
    identity = library.config()["wiki_id"]
    files = [
        "raw/notes/a.md",
        "wiki/theses/b.md",
        "lore/relations.jsonl",
        "output/c.md",
        "schema.md",
        "README.md",
    ]
    config = frontmatter.replace(
        (library.path / "config.md").read_text(encoding="utf-8"), {"title": "休假制度"}
    ).encode()
    revision, _ = library.apply({**dict.fromkeys(files, b"x\n"), "config.md": config}, "config", "x")
    assert revision == 2 and library.config()["title"] == "休假制度"
    assert library.apply(dict.fromkeys(files, None), "config", "x")[0] == 3
    assert not (library.path / "schema.md").exists() and library.config()["wiki_id"] == identity
    before = state(library.path)
    with pytest.raises(ValueError):  # nothing to delete
        library.apply({"raw/notes/none.md": None}, "config", "x")
    assert state(library.path) == before


ANOTHER = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"  # a well-formed wiki_id, that of no library of the tests


@pytest.mark.parametrize(
    "how",
    [
        "deleted",
        "without a wiki_id",
        "that cannot be read",
        "with the wiki_id of another library",  # well-formed, and still not this library
    ],
)
def test_apply_never_leaves_a_config_md_that_names_another_library_or_none(library, how):
    """The identity is read before a write that did not end is undone: a ``config.md`` that names no
    library would make the undoing, and every later write, impossible. One that names another
    library is refused as well: the object was opened for one ``wiki_id``."""
    identity = (library.path / "config.md").read_bytes()
    mine = library.config()["wiki_id"].encode()
    written = {
        "deleted": None,
        "without a wiki_id": identity.replace(b"wiki_id: ", b"identity: "),
        "that cannot be read": identity.replace(b"---\n\n# Wiki", b"tags:\n  a: b\n---\n\n# Wiki"),
        "with the wiki_id of another library": identity.replace(mine, ANOTHER.encode()),
    }[how]
    before = state(library.path)
    with pytest.raises(LibraryError) as refused:
        library.apply({"config.md": written, "raw/notes/x.md": b"x\n"}, "config", "x")
    assert refused.value.reason == "not-a-library" and "config.md" in str(refused.value)
    assert {
        "deleted": "cannot be deleted",
        "without a wiki_id": "wiki_id is missing or malformed",
        "that cannot be read": "cannot be read",
        "with the wiki_id of another library": f"names library {ANOTHER}, not this one",
    }[how] in str(refused.value)  # which of the refusals it is
    assert state(library.path) == before and names(library.path / ".lore") == []
    renamed = frontmatter.replace(identity.decode("utf-8"), {"title": "休假制度"}).encode("utf-8")
    assert (
        library.apply({"config.md": renamed}, "config", "updated config")[0] == 2
    )  # title and description stay; so does the wiki_id
    assert library.config()["title"] == "休假制度" and library.config()["wiki_id"].encode() == mine


def test_a_work_tree_with_changes_refuses_apply_and_is_left_as_it_is(library):
    first = stored(library, "rules.md", FIRST)
    (library.path / "wiki/topics/hand.md").write_text("hand", encoding="utf-8")
    before = state(library.path)
    with pytest.raises(LibraryError) as refused:
        library.apply({first: b"changed\n"}, "ingest", "x")
    assert refused.value.reason == "dirty-tree" and state(library.path) == before
    library.sync()  # the caller syncs first; then the write goes through
    assert library.apply({first: b"changed\n"}, "ingest", "x")[0] == 4


@pytest.mark.parametrize(
    "where, reason", [("commit", "git-failed"), ("add", "git-failed"), ("swap", "io-failure")]
)
def test_a_failed_apply_leaves_the_library_as_it_was_and_no_object_behind(
    library, monkeypatch, where, reason
):
    first = stored(library, "rules.md", FIRST)
    second = stored(library, "plan.csv", b"a,b\n1,2\n")
    before = (state(library.path), loose(library), objects(library))
    if where == "swap":

        def failing_swap(changes):
            raise OSError(28, "injected: no space left")

        monkeypatch.setattr(library, "_swap", failing_swap)
    else:
        failing(library, monkeypatch, where)
    with pytest.raises(LibraryError) as refused:
        library.apply({first: b"rejected content\n", second: None, "raw/notes/n.md": b"new\n"}, "ingest", "x")
    assert refused.value.reason == reason
    # The files, the index, the history, and every object the write stored: all as before.
    assert (state(library.path), loose(library), objects(library)) == before
    assert names(library.path / ".lore") == []
    monkeypatch.undo()
    assert library.apply({first: b"changed\n"}, "ingest", "x")[0] == 4  # the library still takes writes


# ---- what stays open after a read or a write ---------------------------------------------


def opened():
    """How many descriptors this process holds open."""
    return len(os.listdir("/dev/fd"))


needs_proc_descriptors = pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="no /dev/fd here")


@needs_proc_descriptors
def test_a_file_below_a_directory_that_is_not_there_leaves_no_descriptor_open(library):
    """A path whose directory is not there is an ordinary outcome (the file is not there), and the
    way to it starts from a copy of the descriptor of the library. CI stopped with ``Too many open
    files`` while every copy of that kind stayed open."""
    before = opened()
    for _ in range(50):
        assert library_disk._load(library._root, ".lore/none/file.md") is None
        library_disk._remove(library._root, ".lore/none/file.md")
        assert library_disk._load(library._root, "raw/articles/none/deeper/file.md") is None
        for reading in (library._sources, library._indexes_below):
            with pytest.raises(LibraryError) as missing:
                reading("raw/none/deeper" if reading is library._sources else "raw/none")
            assert missing.value.reason == "path-missing"
    assert opened() == before


@needs_proc_descriptors
def test_an_apply_that_is_refused_for_a_file_that_is_not_there_leaves_no_descriptor_open(library):
    """``apply`` looks for every file it is asked to delete; one below a directory that is not
    there costs a lookup on the way, and the refusal must not cost a descriptor as well."""
    before = opened()
    for _ in range(20):
        with pytest.raises(ValueError) as refused:
            library.apply({"raw/articles/none/deeper/file.md": None}, "remove-source", "x")
        assert "nothing to delete" in str(refused.value)
        assert names(library.path / ".lore") == []
    assert library.revision() == 1 and opened() == before


@needs_proc_descriptors
def test_a_clone_is_opened_read_synced_and_written_to_without_leaving_anything_open(tmp_path, monkeypatch):
    """A clone has no ``.lore/`` and no ``lore/``: Git keeps no empty directory. Opening, reading
    and writing it is what a service does over and over in one process."""
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    origin = DiskLibrary.create(tmp_path / "origin", name="origin", clock=clock())
    stored(origin, "rules.md", FIRST)
    origin.close()
    clone = tmp_path / "clone"
    git("clone", "--quiet", str(tmp_path / "origin"), str(clone), cwd=tmp_path)
    assert not (clone / ".lore").exists() and not (clone / "lore").exists()
    before = opened()
    for _ in range(20):
        deeper = clone / "raw/notes/nested/deeper"
        deeper.mkdir(parents=True, exist_ok=True)
        (deeper / "by-hand.md").write_bytes(b"deeper\n")  # a directory llm-wiki wants an index in
        with DiskLibrary.open(clone, clock=clock()) as library:
            library.sources(), library.articles(), library.config(), library.log(), library.history()
            library.sync()
            with pytest.raises(ValueError):
                library.apply({"raw/articles/none/deeper/file.md": None}, "remove-source", "x")
            library.sources()
    assert opened() == before


# ---- the summary of an upload keeps no character YAML cannot read (LL-186-2) --------------


def test_the_summary_of_an_upload_keeps_no_control_character():
    path, content = raw_file("notes.md", b"\x1b[31mred text\nbody\n", ingested=DAY)
    fields = frontmatter.load(frontmatter.split(content.decode("utf-8"))[0])
    assert "\x1b" not in fields["summary"]  # the ESC of an ANSI color code is not kept
    assert fields["summary"] == "[31mred text"


def test_a_raw_file_that_cannot_read_back_is_refused(monkeypatch):
    monkeypatch.setattr(library_disk, "_summary", lambda body, title: "\x1bbad")
    with pytest.raises(LibraryError) as refused:
        raw_file("notes.md", b"body\n", ingested=DAY)
    assert refused.value.reason == "invalid-source-file"


# ---- a library that was closed refuses everything (LL-186-3) ------------------------------


def test_a_closed_library_refuses_every_method_and_reads_no_file(library, tmp_path, monkeypatch):
    stored(library, "rules.md", FIRST)
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "config.md").write_bytes(
        b'---\ntitle: "Fake"\nwiki_id: "fake"\n---\n\nwhat a closed library must not read\n'
    )
    monkeypatch.chdir(fake)
    library.close()
    calls = {
        "sources": lambda: library.sources(),
        "articles": lambda: library.articles(),
        "config": lambda: library.config(),
        "log": lambda: library.log(),
        "record": lambda: library.record("no-such-id"),
        "read_bytes": lambda: library.read_bytes("raw/articles/2026-12-20-rules.md"),
        "read_source": lambda: library.read_source("raw/articles/2026-12-20-rules.md"),
        "sync": lambda: library.sync(),
        "apply": lambda: library.apply({}, "ingest", "x"),
        "revision": lambda: library.revision(),
    }
    for name, call in calls.items():
        with pytest.raises(LibraryError) as refused:
            call()
        assert refused.value.reason == "library-closed", name
    library.close()  # closing again is still nothing


# ---- raw_source checks the path as read_source does (LL-186-4) ----------------------------


def test_raw_source_refuses_what_read_source_refuses(library, tmp_path):
    stored(library, "rules.md", FIRST)
    (library.path / "raw/articles/link.md").symlink_to(tmp_path / "outside.md")
    (tmp_path / "outside.md").write_bytes(b"outside the library\n")
    for bad in ("../outside.md", "raw/../../outside.md", "raw/articles/link.md"):
        with pytest.raises(LibraryError) as raw_error:
            library.raw_source(bad)
        with pytest.raises(LibraryError) as read_error:
            library.read_source(bad)
        assert raw_error.value.reason == read_error.value.reason
    assert (tmp_path / "outside.md").read_bytes() == b"outside the library\n"  # not one byte read


# ---- a position map that cannot be read is invalid-source-file (LL-186-5) -----------------


def kept_pdf(library):
    """A raw PDF file, its original and its position map, the way an upload leaves them."""
    original = b"%PDF-1.4 by hand\n"
    body = b"page one line\npage two line\n"
    digest = library_disk._digest(original)
    path, content = raw_file("doc.pdf", original, body=body, ingested=DAY, more={"lore_sha256": digest})
    name = path.rsplit("/", 1)[-1].removesuffix(".md")
    positions = f"{LORE}/sources/papers/{name}.json"
    mapping = {"body_sha256": library_disk._digest(body), "page_count": 2, "page_starts": [1, 2]}
    library.apply(
        {
            f"{LORE}/originals/{digest}.pdf": original,
            path: content,
            positions: json.dumps(mapping).encode("utf-8"),
        },
        "ingest",
        "doc.pdf",
    )
    return path, positions


def test_a_position_map_that_is_not_json_is_invalid_source_file(library):
    path, positions = kept_pdf(library)
    library.apply({positions: b"not json\n"}, "ingest", "the map is broken")
    with pytest.raises(LibraryError) as refused:
        library.read_source(path)
    assert refused.value.reason == "invalid-source-file" and positions in str(refused.value)


def test_a_position_map_without_page_starts_is_invalid_source_file(library):
    path, positions = kept_pdf(library)
    library.apply({positions: b'{"body_sha256": "abc"}\n'}, "ingest", "the map has no page_starts")
    with pytest.raises(LibraryError) as refused:
        library.read_source(path)
    assert refused.value.reason == "invalid-source-file" and positions in str(refused.value)


def test_a_stale_position_map_is_invalid_source_file(library):
    path, positions = kept_pdf(library)
    mapping = {"body_sha256": "0" * 64, "page_count": 2, "page_starts": [1, 2]}
    library.apply({positions: json.dumps(mapping).encode("utf-8")}, "ingest", "the map is stale")
    with pytest.raises(LibraryError) as refused:
        library.read_source(path)
    assert refused.value.reason == "invalid-source-file"
    assert "stale" in str(refused.value)


def test_a_library_without_a_position_map_reads_its_pdf_without_pages(library):
    path, positions = kept_pdf(library)
    library.apply({positions: None}, "ingest", "the map is gone")
    source = library.read_source(path)  # no map: no pages, and no error
    assert source is not None


# ---- the names of a raw directory hold the unreadable too (LL-186-6) ----------------------


def test_the_names_of_a_raw_directory_hold_the_unreadable_too(library):
    stored(library, "rules.md", FIRST)
    hand(library, "raw/articles/2026-12-20-x.md", b"---\ntitle: [\n---\n\nbroken\n")
    assert library.raw_names("articles") == ["2026-12-20-rules.md", "2026-12-20-x.md"]
    with pytest.raises(ValueError):
        library.raw_names("nowhere")


# ---- a new directory is persisted (LL-186-7) ----------------------------------------------


def test_making_a_directory_fsyncs_the_one_above_but_an_existing_one_is_left(library, monkeypatch):
    synced = []
    original_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), original_fsync(fd))[1])
    root = library._root_fd()
    wiki = _chain(root, WIKI)
    try:
        count = len(synced)
        directory = _directory(wiki, "new", create=True)
        os.close(directory)
        assert synced[count:] == [wiki]  # the directory above was fsynced once
        _directory(wiki, "new", create=True)  # it is there now
        assert synced[count:] == [wiki]  # nothing more
    finally:
        os.close(wiki)


def test_creating_a_library_fsyncs_its_entries(tmp_path, monkeypatch):
    opened = {}
    synced = []
    original_open, original_close, original_fsync = os.open, os.close, os.fsync

    def recording_open(path, flags, *arguments, **keywords):
        descriptor = original_open(path, flags, *arguments, **keywords)
        opened[descriptor] = str(path)
        return descriptor

    def recording_close(descriptor):
        opened.pop(descriptor, None)
        return original_close(descriptor)

    def recording_fsync(descriptor):
        synced.append(opened.get(descriptor))
        return original_fsync(descriptor)

    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "close", recording_close)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())
    try:
        assert str(library.path) in synced  # the layer of topics/ was fsynced
    finally:
        library.close()
