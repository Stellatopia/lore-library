"""Explicit cross-branch replay: set LL59_ROOT to the pinned CLI checkout before running."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pipeline import cite, search
from test_evidence_withdrawal import remove


@pytest.mark.usefixtures("fresh")
def test_cli_reads_the_original_after_indexing_and_respects_withdrawal(rigs, qmd_bin):
    cli = Path(os.environ["LL59_ROOT"]).resolve() / "lab" / "query.py"
    rig = rigs("ll59-live", qmd=qmd_bin)
    lid = rig.library()["id"]
    raw = rig.upload(lid, "facts.md", b"# Trail\nbeacon color: amber\n")
    marker = "qmdcobaltmarker"
    page = "# Trail\n\n" + marker + " " + cite(raw, 2) + "\n"
    published = rig.c.put(
        rig.url(lid) + "/wiki/01-trail.md",
        content=page.encode(),
        headers={"content-type": "text/markdown", "if-match": '"0"'},
    )
    assert published.status_code == 200 and published.json()["index_current"], published.text
    assert search(rig, lid, marker).json()["hits"]

    def run():
        proc = subprocess.run(
            [sys.executable, "-B", str(cli), str(rig.service.port), lid, marker, "beacon"],
            env={
                "PATH": os.environ["PATH"],
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                "NO_PROXY": "127.0.0.1",
            },
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        return json.loads(proc.stdout)

    def verify():
        result = run()
        assert result["text"] == "beacon color: amber"
        ref = result["reference"]
        assert (ref["source_id"], ref["content_sha256"], ref["start_line"], ref["end_line"]) == (
            raw["id"],
            raw["sha256"],
            2,
            2,
        )

    verify()
    rig.restart()
    verify()
    remove(rig, lid, raw)
    assert run() == {"path": "empty", "reference": None}
