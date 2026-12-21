"""The checker and the renderers of llm-wiki on a library this module made (LL-L2c-1).

These tests use ``scripts/llm-wiki`` of nvk/llm-wiki at ``d60674f`` and are skipped unless
``LORE_LIBRARY_TEST_LLM_WIKI_BIN`` names that script. CI does not set the variable.

The checker runs without ``--fix`` (with it the checker changes the library). The library is named
on its command line: without a path it would look for the hub of whoever runs the tests, and it
gets a ``HOME`` of its own for the same reason. For the renderers the script is loaded as a module
and asked for the text it gives to the directories of the library: llm-wiki writes nothing here.
"""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys

import pytest
from library_files import DAY, hand, stored
from library_tools import clock

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary, raw_file

FIRST = b"first line\nsecond line\n"
COUNTS = {"critical": 0, "warning": 2, "suggestion": 0, "info": 0}  # lore/ and .lore/ are unknown to it
BIN = os.environ.get("LORE_LIBRARY_TEST_LLM_WIKI_BIN")
pytestmark = pytest.mark.skipif(not BIN, reason="LORE_LIBRARY_TEST_LLM_WIKI_BIN is not set")


def library_at(tmp_path, monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    return DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())


def lint(tmp_path, library):
    """What the checker of llm-wiki reports on the library, as its JSON says it."""
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, BIN, "lint", "--json", str(library.path)],
        cwd=tmp_path,
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"the checker did not answer in JSON:\n{result.stdout}\n{result.stderr}")
    assert report["root"] == str(library.path.resolve())  # this library, and no other
    return report


def checker(monkeypatch):
    """The script of llm-wiki as a module, with its today the day of the tests."""
    monkeypatch.setenv("LLM_WIKI_TODAY", DAY.isoformat())
    loader = importlib.machinery.SourceFileLoader("llm_wiki_of_the_tests", BIN)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def nothing_to_fix(report):
    """Nothing the checker would change itself: no fix was made (it runs without ``--fix``), and
    no finding is one it can fix."""
    return report["fixes"] == [] and not any(issue["fixable"] for issue in report["issues"])


def test_a_new_library_passes_the_checker_of_llm_wiki(tmp_path, monkeypatch):
    """Two warnings, for lore/ and .lore/, and nothing else."""
    library = library_at(tmp_path, monkeypatch)
    try:
        assert not list(library.path.rglob(".DS_Store"))  # it is a warning of its own
        report = lint(tmp_path, library)
    finally:
        library.close()
    assert report["counts"] == COUNTS, report
    assert sorted(issue["path"] for issue in report["issues"]) == [".lore", "lore"]
    assert nothing_to_fix(report)


def test_a_library_with_a_stored_source_passes_the_checker_of_llm_wiki(tmp_path, monkeypatch):
    """Still the two warnings, and one suggestion per source: none is cited by an article."""
    library = library_at(tmp_path, monkeypatch)
    try:
        path = stored(library, "rules.md", FIRST)
        report = lint(tmp_path, library)
    finally:
        library.close()
    assert report["counts"] == {**COUNTS, "suggestion": 1}, report
    assert [issue["path"] for issue in report["issues"] if issue["severity"] == "suggestion"] == [path]
    assert nothing_to_fix(report)


@pytest.mark.parametrize("title", ["Notes", "考勤制度"])
def test_the_starting_schema_is_what_llm_wiki_writes(tmp_path, monkeypatch, title):
    """``default_schema_text`` of llm-wiki for the library's own directory, on the day of the tests,
    byte for byte. The library writes ``config.md`` before ``schema.md``, and llm-wiki names the
    topic after the title of ``config.md`` when the file is there: once with the title Kover gave,
    unlike the name of the directory, once with the name itself, spelled as llm-wiki spells it."""
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    library = DiskLibrary.create(tmp_path / "notes", name="notes", title=title, clock=clock())
    try:
        schema = (library.path / "schema.md").read_text(encoding="utf-8")
        template = schema.split("## LoreLibrary Relations", 1)[0]
    finally:
        library.close()
    assert checker(monkeypatch).default_schema_text(library.path) + "\n" == template


RENDERERS = {  # what llm-wiki regenerates the index of a directory with, by the contract of the directory
    "raw-root": "render_category_pointer_index",
    "wiki-root": "render_category_pointer_index",
    "raw-files": "render_direct_file_index",
    "direct-files": "render_direct_file_index",
    "output": "render_output_index",
}
SAME = ("raw-root", "wiki-root", "output")  # written as llm-wiki writes them, the second line too


def test_the_indexes_are_what_llm_wiki_writes_but_for_the_second_line(tmp_path, monkeypatch):
    """The index of a directory differs in the second line only; the indexes of ``raw/``, ``wiki/``
    and ``output/`` are the same text."""
    library = library_at(tmp_path, monkeypatch)
    try:
        stored(library, "rules.md", FIRST)
        article = (  # an article as the library stores one: its front matter is read for its row
            b'---\ntitle: "Rules"\ncategory: "concept"\ncreated: 2026-12-20\nupdated: 2026-12-20\n'
            b'tags: [wiki]\nsummary: "about rules"\nsources:\n  - raw/articles/2026-12-20-rules.md\n'
            b"---\n\n# Rules\n"
        )
        library.apply(
            {"wiki/concepts/rules.md": article}, "compile", "1 sources -> 1 new, 0 updated, 0 not accepted"
        )
        (library.path / "raw/articles/news/daily").mkdir(parents=True)
        for made in (  # a namespace below a type, made by hand; one of the two keeps a space in its name
            ("raw/articles/news/daily/2026-12-20-latest.md", "latest.md", b"latest\n"),
            ("raw/articles/news/my note (v2).md", "my note (v2).md", b"note\n"),
        ):
            hand(library, made[0], raw_file(made[1], made[2], ingested=DAY)[1])
        library.sync()
        root = library.path.resolve()
        wiki = checker(monkeypatch)
        context = wiki.LintContext(root)
        written = {}
        for directory in sorted(path for path in root.rglob("*") if path.is_dir()):
            relative = directory.relative_to(root)
            if relative.parts[0] in ("raw", "wiki", "output"):
                contract = wiki.index_contract(root, directory)
                written[relative.as_posix()] = (
                    contract,
                    getattr(wiki, RENDERERS[contract])(context, directory, contract),
                )
    finally:
        library.close()
    assert sorted(written) == [
        "output",
        "raw",
        "raw/articles",
        "raw/articles/news",
        "raw/articles/news/daily",
        "raw/data",
        "raw/notes",
        "raw/papers",
        "raw/repos",
        "wiki",
        "wiki/concepts",
        "wiki/references",
        "wiki/theses",
        "wiki/topics",
    ]  # every directory has its index
    for directory, (contract, text) in written.items():
        ours = (root / directory / "_index.md").read_text(encoding="utf-8")
        if contract in SAME:
            assert ours == text, directory
        else:
            lines = text.split("\n")
            assert lines[1] == "> Generated by local llm-wiki lint.", directory
            assert ours.split("\n") == ["> Generated by LoreLibrary.", *lines[1:]], directory
