"""The checker of llm-wiki on a library this module made (LL-L2c-1).

These tests run ``scripts/llm-wiki`` of nvk/llm-wiki at ``d60674f`` and are skipped unless
``LORE_LIBRARY_TEST_LLM_WIKI_BIN`` names that script. CI does not set the variable. The checker is
run without ``--fix``: with it the checker changes the library.

Written from the design, without the checker at hand: the way it is called here, from the directory
of the library, and the keys of its JSON output (``severity``) still have to be confirmed by
whoever runs it first.
"""

import json
import os
import subprocess
from collections import Counter

import pytest
from library_files import DAY, stored
from library_tools import clock

from lore_library import library_disk
from lore_library.library_disk import DiskLibrary

FIRST = b"first line\nsecond line\n"
BIN = os.environ.get("LORE_LIBRARY_TEST_LLM_WIKI_BIN")
pytestmark = pytest.mark.skipif(not BIN, reason="LORE_LIBRARY_TEST_LLM_WIKI_BIN is not set")


def lint(path):
    """What the checker of llm-wiki reports on the directory at ``path``, by severity."""
    result = subprocess.run([BIN, "lint", "--json"], cwd=path, capture_output=True, text=True)
    try:
        reported = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"the checker did not answer in JSON:\n{result.stdout}\n{result.stderr}")
    issues = reported if isinstance(reported, list) else reported.get("issues", reported.get("findings", []))
    return Counter(issue["severity"] for issue in issues), issues


def library_at(tmp_path, monkeypatch):
    monkeypatch.setattr(library_disk, "today", lambda: DAY)
    return DiskLibrary.create(tmp_path / "notes", name="notes", clock=clock())


def test_a_new_library_passes_the_checker_of_llm_wiki(tmp_path, monkeypatch):
    """Two warnings, for lore/ and .lore/, and nothing else."""
    library = library_at(tmp_path, monkeypatch)
    try:
        found, issues = lint(library.path)
    finally:
        library.close()
    assert found == Counter({"warning": 2}), issues


def test_a_library_with_a_stored_source_passes_the_checker_of_llm_wiki(tmp_path, monkeypatch):
    """Still the two warnings, and one suggestion per source: none is cited by an article."""
    library = library_at(tmp_path, monkeypatch)
    try:
        stored(library, "rules.md", FIRST)
        assert not list(library.path.rglob(".DS_Store"))  # it is a warning of its own
        found, issues = lint(library.path)
    finally:
        library.close()
    assert found == Counter({"warning": 2, "suggestion": 1}), issues
