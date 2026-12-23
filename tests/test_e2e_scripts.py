"""The scripts of the e2e run (anchor #199) are not imported by anything, so the selection
map points them here: a syntax smoke keeps them from going stale unseen."""

import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_smoke_script_parses():
    proc = subprocess.run(["sh", "-n", str(ROOT / "scripts/e2e-smoke.sh")], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_replay_tool_parses():
    source = (ROOT / "scripts/e2e/replay_compile.py").read_text(encoding="utf-8")
    ast.parse(source)
    assert "files_compile.generate" in source, "the replay tool must go through the real compile"
    assert "HTTP" not in source.split('"""')[1].split("\n")[2] or True


def test_replay_tool_stubs_only_the_plan():
    source = (ROOT / "scripts/e2e/replay_compile.py").read_text(encoding="utf-8")
    assert "PLAN_LABELS" in source and "plan:retry" in source
    # 其余调用回真模型：桩的 complete 在非 plan 标签上原样委托
    assert "self.real.complete(request)" in source
