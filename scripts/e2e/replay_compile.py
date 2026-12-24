#!/usr/bin/env python3
"""e2e 专用（anchor #199）：用一份人工核对过的编译计划跑一次编译。

不走 HTTP、不进生产路径：像测试那样直接调 ``lore_library.files_compile.generate()``。
模型桩只替「列计划」这一次调用（label ``plan`` / ``plan:retry``）——计划从计划文件读，是
人工核对过的；之后的调用（写正文、引文核对、发布）全部走真实模型（模型从环境取，和服务的
环境变量一样，如 ``LORE_LIBRARY_MODEL`` / token 命令）。

隔离什么：规划这一步（#199 的三次编译都败在 ``compile-plan-invalid``）。计划是人工核对后
重放的，**自由规划没有在这一步验证**；编译再失败就不是规划的问题，证据里要这样写。
这份核对过的计划怎么来的也要记下来（真模型先排一次、谁核对路径和上限）。

用法（先起库、传少量合成来源；环境变量照服务的环境文件来）::

    uv run python scripts/e2e/replay_compile.py <库根目录> <库号> <计划文件> <结果目录>

计划文件：一次真实编译失败留下的计划原文（运行记录里 label ``plan`` 的回复），人工核对过
文章路径、slug、上限以后存成文件。结果目录收到编译报告（JSON）和运行记录。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from lore_library.files_compile import generate  # noqa: E402
from lore_library.knowledge.llm import ModelRequest  # noqa: E402
from lore_library.library_hub import LibraryHub  # noqa: E402
from lore_library.runs import new_run  # noqa: E402

PLAN_LABELS = ("plan", "plan:retry")


class ReplayedPlanModel:
    """「列计划」这一次调用回放核对过的计划；其余调用照原样问真模型。"""

    def __init__(self, plan_text, real):
        self.plan_text = plan_text
        self.real = real
        self.settings = getattr(real, "settings", None)

    def complete(self, request: ModelRequest):
        if request.label in PLAN_LABELS:
            time.sleep(0)  # 与真实调用同形：返回文本，无 usage；报告里的 usage 记录只来自真调用
            return _FakeResponse(self.plan_text)
        return self.real.complete(request)


class _FakeResponse:
    """plan 调用的回应：只有文本，其余字段与真品同形（报告只从这里取 text）。"""

    def __init__(self, text):
        self.text = text
        self.usage = None
        self.record = {
            "outcome": "ok",
            "label": "plan",
            "request": {},
            "response": {"model": "replayed-plan"},
            "usage": None,
        }
        self.finish_reason = "replayed-plan"


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 2
    root, out = Path(argv[0]), Path(argv[3])
    library_id, plan_file = argv[1], argv[2]
    plan_text = Path(plan_file).read_text(encoding="utf-8")
    try:  # 计划必须是 JSON 对象：核对过 ≠ 合法，先挡一下
        json.loads(plan_text)
    except ValueError as error:
        print(f"计划文件不是合法 JSON：{error}", file=sys.stderr)
        return 2
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    from lore_library.files_index import RefreshHooks, home_of, qmd_factory
    from lore_library.files_relations import CompileHooks
    from lore_library.knowledge.llm import HttpModel

    real = HttpModel.from_env()
    hub = LibraryHub.open(root)
    with hub:
        library = hub.open_library(library_id)
        hooks_home = home_of(out)
        # 和服务一样：编译收尾刷新索引
        hooks = RefreshHooks(CompileHooks(), qmd_factory(hooks_home), hooks_home)
        run = new_run(out, "compile", library_id)
        report = generate(library, ReplayedPlanModel(plan_text, real), hooks, "incremental", run)
        run.finish(report)
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    k: report.get(k)
                    for k in ("status", "published", "failure_reason", "model_calls", "duration_s", "run_id")
                },
                ensure_ascii=False,
            )
        )
        return 0 if report.get("status") == "completed" and report.get("published") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
