"""The checker of llm-wiki on a library root this module made (LL-L2c-2a).

This test uses ``scripts/llm-wiki`` of nvk/llm-wiki at ``d60674f`` and is skipped unless
``LORE_LIBRARY_TEST_LLM_WIKI_BIN`` names that script. CI does not set the variable.

The checker runs without ``--fix``, on the root named on its command line, with a ``HOME`` of its
own: without a path it would look for the hub of whoever runs the tests.

Not here yet: the comparison, byte for byte, of the index of the root with what ``write_hub_index``
of llm-wiki writes and of ``wikis.json`` with what ``write_registry`` writes. The shape of both is
the one the design names; whether the text is that of llm-wiki is not established by this file.
"""

import json
import os
import subprocess
import sys

import pytest
from library_files import DAY, names
from library_tools import clock

from lore_library import library_disk, library_hub
from lore_library.library_hub import LibraryHub

TITLE = "考勤和休假制度"
NOTHING = {"critical": 0, "warning": 0, "suggestion": 0, "info": 0}
BIN = os.environ.get("LORE_LIBRARY_TEST_LLM_WIKI_BIN")
pytestmark = pytest.mark.skipif(not BIN, reason="LORE_LIBRARY_TEST_LLM_WIKI_BIN is not set")


def lint(tmp_path, root):
    """What the checker of llm-wiki reports on the root, as its JSON says it."""
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, BIN, "lint", "--json", str(root)],
        cwd=tmp_path,
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(f"the checker did not answer in JSON:\n{result.stdout}\n{result.stderr}")
    assert report["root"] == str(root.resolve())  # this root, and no other
    return report


def test_a_root_that_holds_a_library_passes_the_checker_of_llm_wiki(tmp_path, monkeypatch):
    """No finding of any kind: the root is laid out as llm-wiki lays out its hub, and its index is
    one the checker finds nothing to say about."""
    for module in (library_disk, library_hub):
        monkeypatch.setattr(module, "today", lambda: DAY)
    root = tmp_path / "root"
    root.mkdir()
    hub = LibraryHub.open(root, clock=clock())
    try:
        hub.create(name="attendance", title=TITLE, description=TITLE).close()
        assert not list(root.rglob(".DS_Store"))  # it is a warning of its own
        report = lint(tmp_path, root)
    finally:
        hub.close()
    assert names(root) == ["_index.md", "log.md", "topics", "wikis.json"], report
    assert report["counts"] == NOTHING, report
    assert report["issues"] == [] and report["fixes"] == [], report
