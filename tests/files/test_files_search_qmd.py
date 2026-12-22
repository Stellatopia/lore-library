"""Search against the real QMD (LL-L6a-2 #144): the checks a fake cannot answer.

They run on the Mac when ``LORE_LIBRARY_TEST_QMD_BIN`` names the binary; anywhere else they are
skipped. Every test builds a temporary library and its QMD directories below ``tmp_path``.
"""

import os
from pathlib import Path

import pytest

from files.files_tools import service

BINARY = os.environ.get("LORE_LIBRARY_TEST_QMD_BIN")
if not BINARY and Path("/opt/homebrew/bin/qmd").exists():
    BINARY = "/opt/homebrew/bin/qmd"

pytestmark = pytest.mark.skipif(
    not BINARY or not Path(BINARY).exists(), reason="the real QMD of this Mac is not named"
)

SOURCE = "全职员工每年享有十天带薪休假，按入职日期折算。\n"


def a_compiled_library(client, library_id, library):
    uploaded = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content=SOURCE.encode("utf-8"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 201, uploaded.text
    path = uploaded.json()["path"]
    article = (
        "---\n"
        'title: "年假规定"\n'
        'category: "reference"\n'
        f'sources: ["{path}"]\n'
        'updated: "2026-12-20"\n'
        "---\n"
        "\n"
        "# 年假规定\n"
        "\n"
        "全职员工每年享有十天带薪休假，按入职日期折算。[^k1]\n"
        "\n"
        f'[^k1]: "全职员工每年享有十天带薪休假，按入职日期折算。" — [年假规定](<{path}#L1>)\n'
    )
    library.apply({"wiki/references/annual-leave.md": article.encode("utf-8")}, "compile", "annual leave")
    return path


def test_the_real_qmd_output_is_parsed_and_the_article_is_found(tmp_path, monkeypatch):
    monkeypatch.setenv("LORE_LIBRARY_QMD_BIN", BINARY)
    with service(monkeypatch, tmp_path) as client:
        made = client.post("/v1/libraries", json={"name": "attendance", "title": "考勤和休假"})
        library_id = made.json()["id"]
        library = client.app.state.libraries.get(library_id)
        a_compiled_library(client, library_id, library)

        answer = client.post(f"/v1/libraries/{library_id}/search", json={"query": "带薪休假"})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["fallback"] is False
        hit = body["hits"][0]
        assert hit["layer"] == "wiki"
        assert hit["document"]["filename"] == "wiki/references/annual-leave.md"
        assert "@@" not in hit["snippet"]
        assert hit["mapping_status"] == "mapped"
        assert len(hit["source_refs"]) == 1
        assert hit["source_refs"][0]["text"] == "全职员工每年享有十天带薪休假，按入职日期折算。"
        assert hit["title"] == "年假规定"
        # Nothing of QMD lands in the library: its work tree stays clean.
        assert library.git.command(["status", "--porcelain"]).stdout.strip() == b""

        # A word in the title and not in the body: the hit is the header block.
        title = client.post(f"/v1/libraries/{library_id}/search", json={"query": "年假"})
        assert title.status_code == 200, title.text
        title_hit = title.json()["hits"][0]
        assert title_hit["mapping_status"] == "mapped"
        assert title_hit["source_refs"]
        assert title_hit["document"]["end_line"] < 8  # the body begins at line 8

        # A word that only the root _index.md holds is dropped from the hits.
        index_only = client.post(f"/v1/libraries/{library_id}/search", json={"query": "All Sources"})
        assert index_only.status_code == 200, index_only.text
        assert all(not hit["document"]["filename"].endswith("_index.md") for hit in index_only.json()["hits"])
