#!/usr/bin/env python3
"""e2e 专用（anchor #199）：用一份人工核对过的编译计划跑一次编译。

通过 compile_library 调用 ``lore_library.files_compile.generate()``。运行前先停用同一库的服务。
只替换列计划的调用（label ``plan`` / ``plan:retry``），从文件读入人工核过的计划。
全文计划不重复调用模型阅读来源，按行规划仍需阅读核对。写正文及必要的修复使用环境配置的模型。引文核对和发布沿用原编译流程。

隔离什么：规划这一步（#199 的三次历史失败有两次在规划，一次在正文）。计划是人工核对后
重放的，**自由规划没有在这一步验证**。计划仍须通过正常校验，失败时保留原始报告。
这份核对过的计划怎么来的也要记下来（真模型先排一次、谁核对路径和上限）。

用法（先起库、传少量合成来源；环境变量照服务的环境文件来）::

    uv run python scripts/e2e/replay_compile.py <库根目录> <库号> <计划文件> <结果目录>

计划文件：一次真实编译失败留下的计划原文（运行记录里 label ``plan`` 的回复），人工核对过
文章路径、slug、上限以后存成文件。结果目录收到编译报告（JSON）和运行记录。
重放标为 replayed，model_calls 和 usage 只统计本次向模型发送的调用。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from lore_library.files_compile import CompileRuntime, compile_library  # noqa: E402
from lore_library.knowledge.llm import HttpModel, ModelRequest, ModelResponse  # noqa: E402
from lore_library.library_hub import LibraryHub  # noqa: E402

PLAN_LABELS = ("plan", "plan:retry")


class ReplayedPlanModel:
    """「列计划」这一次调用回放核对过的计划；其余调用照原样问真模型。"""

    def __init__(self, plan_text, real, *, replay_full_text=False):
        self.replay_full_text = replay_full_text
        self.plan_text = plan_text
        self.real = real
        self.settings = getattr(real, "settings", None)

    def complete(self, request: ModelRequest):
        if request.label in PLAN_LABELS:
            return ModelResponse(
                text=self.plan_text,
                usage=None,
                record={
                    "label": request.label,
                    "outcome": "replayed",
                    "response": {"content": self.plan_text},
                },
            )
        return self.real.complete(request)


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 2
    root, out = Path(argv[0]), Path(argv[3])
    library_id, plan_file = argv[1], argv[2]
    out.mkdir(parents=True, exist_ok=True)
    try:
        plan_text = Path(plan_file).read_text(encoding="utf-8")
        plan = json.loads(plan_text)
        if not isinstance(plan, dict):
            raise ValueError("计划必须是 JSON 对象")
    except (ValueError, OSError) as error:
        failure = {
            "status": "failed",
            "published": False,
            "failure_reason": "invalid-plan",
            "failure_detail": str(error),
            "articles": [],
            "model_calls": 0,
        }
        (out / "report.json").write_text(json.dumps(failure, ensure_ascii=False), encoding="utf-8")
        print(f"计划文件不可用：{error}", file=sys.stderr)
        return 2

    from lore_library.files_index import RefreshHooks, home_of, qmd_factory
    from lore_library.files_relations import CompileHooks

    home = home_of(out)
    full_text = all(
        isinstance(items, list)
        and all(isinstance(item, dict) and not fields.intersection(item) for item in items)
        for items, fields in (
            (plan.get("articles"), {"ranges"}),
            (plan.get("not_covered"), {"start_line", "end_line"}),
        )
    )
    runtime = CompileRuntime(
        model=lambda: ReplayedPlanModel(plan_text, HttpModel.from_env(), replay_full_text=full_text),
        hooks=RefreshHooks(CompileHooks(), qmd_factory(home), home),
        runtime_dir=out,
    )
    with LibraryHub.open(root) as hub, hub.open_library(library_id) as library:
        report = compile_library(library, "incremental", runtime)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    created = sum(item["action"] == "create" for item in report["articles"])
    fields = ("status", "published", "failure_reason", "model_calls", "usage", "duration_s", "run_id")
    print(json.dumps({**{key: report.get(key) for key in fields}, "created": created}))
    ok = report["status"] == "completed" and report["published"] is True and created > 0
    return 0 if ok and report["run_id"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
