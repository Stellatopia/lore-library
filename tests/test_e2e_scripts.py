"""Exercise the two smoke commands with local synthetic endpoints and a disposable library."""

import ast
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from lore_library.knowledge.llm import ModelRequest, ModelResponse
from lore_library.runs import read_run
from scripts.e2e.replay_compile import ReplayedPlanModel

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "scripts/e2e-smoke.sh"
REPLAY = ROOT / "scripts/e2e/replay_compile.py"
PUBLISHED = {"status": "completed", "published": True, "articles": [{"action": "create"}]}
QUESTIONS = {
    "Q01": "按企业会计准则第 30 号，财务报表至少包括哪几部分？",
    "Q06": "年报里，对占营业收入或营业利润 10% 以上的行业、产品、地区、销售模式，要披露什么？"
    "数据变动多少要说明原因？",
    "Q09": "总资产周转率的分母是“总资产”还是“平均总资产”？",
    "Q11": "“agent”怎么定义？",
    "Q13": "一个会话里最多能同时跑多少个子 agent？",
    "Q15": "MCP 里，工具的错误怎么报告？",
    "Q18": "要评估一个“读年报、回答财务问题”的 agent，评估集该怎么设计？",
    "Q20": "让 agent 读一整份几十页的年报时，怎样控制上下文、防止被内容带偏？",
}


def test_smoke_script_parses():
    proc = subprocess.run(["sh", "-n", str(SMOKE)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_replay_tool_parses():
    source = REPLAY.read_text(encoding="utf-8")
    ast.parse(source)
    assert "files_compile.generate" in source
    assert "PLAN_LABELS" in source and "plan:retry" in source
    assert "self.real.complete(request)" in source


def test_replay_tool_stubs_only_the_plan():
    class Provider:
        def complete(self, request):
            assert request.label == "write:article"
            return response

    response = ModelResponse("article", None, {"outcome": "ok"})
    model = ReplayedPlanModel("checked", Provider())
    for label in ("plan", "plan:retry"):
        reply = model.complete(ModelRequest("", "", 10, label=label))
        assert reply.text == "checked"
        assert reply.record["label"] == label
        assert reply.record["outcome"] == "replayed"
    assert model.complete(ModelRequest("", "", 10, label="write:article")) is response


@pytest.fixture
def smoke(tmp_path):
    questions = []
    out = tmp_path / "out"
    source = tmp_path / "sources" / "group"
    source.mkdir(parents=True)
    (source / "中文 文件.md").write_text("示例", encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.startswith("/v1/libraries/demo/sources?filename="):
                code, result = 201, b"{}"
            elif self.path == "/v1/libraries/demo/wiki/generate":
                code, result = self.server.compile_response
            elif self.path == "/v1/libraries/demo/ask":
                question = json.loads(body)["question"]
                questions.append(question)
                code, answer = self.server.answer
                result = json.dumps(dict(answer, question=question), ensure_ascii=False).encode()
            else:
                self.send_error(404)
                return
            self.send_response(code)
            self.end_headers()
            self.wfile.write(result)

    def invoke(report=PUBLISHED, code=200, *, answer=None, script=SMOKE):
        data = report if isinstance(report, bytes) else json.dumps(report).encode()
        server.compile_response = code, data
        server.answer = answer or (
            200,
            {
                "grounding_status": "grounded",
                "answer": "依据 [E1]",
                "references": [{"path": "raw/a.md"}],
                "run_ok": True,
            },
        )
        proc = subprocess.run(
            ["sh", str(script), f"http://127.0.0.1:{server.server_port}", "demo", source.parent, out],
            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LC_ALL": "C"},
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        assert (out / "compile-1.json").read_bytes() == data
        return proc

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield invoke, questions, out
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    "report, code",
    [
        (b"not JSON", 200),
        ({}, 200),
        (PUBLISHED, 503),
        (dict(PUBLISHED, status="failed"), 200),
        (dict(PUBLISHED, status="running"), 200),
        (dict(PUBLISHED, published=False), 200),
        (dict(PUBLISHED, published="false"), 200),
        (dict(PUBLISHED, articles=[]), 200),
        (dict(PUBLISHED, articles=[{"action": "update"}]), 200),
    ],
)
def test_compile_failure_keeps_report_and_never_asks(smoke, report, code):
    invoke, questions, _ = smoke
    assert invoke(report, code).returncode != 0
    assert questions == []


@pytest.mark.parametrize(
    "answer",
    [
        (200, {"grounding_status": "failed", "run_ok": False}),
        (503, {"detail": "unavailable"}),
        (200, {"grounding_status": "grounded", "references": [], "answer": ""}),
    ],
)
def test_failed_answers_cannot_pass(smoke, answer):
    invoke, questions, out = smoke
    assert invoke(answer=answer).returncode != 0
    assert questions == list(QUESTIONS.values())
    assert all((out / f"ask-{key}.json").is_file() for key in QUESTIONS)


@pytest.mark.parametrize("delimiter", [False, True])
def test_smoke_asks_each_question_once_with_its_number(smoke, tmp_path, delimiter):
    invoke, questions, out = smoke
    expected = QUESTIONS.copy()
    script = SMOKE
    if delimiter:
        expected["Q11"] = "左边 | right | 后续？"
        script = tmp_path / "questions.sh"
        script.write_text(SMOKE.read_text().replace(QUESTIONS["Q11"], expected["Q11"]))
    proc = invoke(script=script)
    assert proc.returncode == 0, proc.stderr
    assert questions == list(expected.values())
    for key, text in expected.items():
        assert json.loads((out / f"ask-{key}.json").read_text())["question"] == text
    assert "中文 文件.md 201" in (out / "upload.log").read_text()


def test_malformed_replay_plan_keeps_a_failure_report(tmp_path):
    plan = tmp_path / "bad.json"
    plan.write_text("[]")
    out = tmp_path / "out"
    proc = subprocess.run(
        [sys.executable, REPLAY, tmp_path / "missing", "demo", plan, out],
        capture_output=True,
        timeout=10,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
    )
    assert proc.returncode != 0
    report = json.loads((out / "report.json").read_text())
    assert report["failure_reason"] == "invalid-plan" and report["model_calls"] == 0


@pytest.mark.parametrize("truncated", [False, True])
def test_replay_counts_only_the_write_and_preserves_its_result(tmp_path, monkeypatch, truncated):
    monkeypatch.syspath_prepend(str(ROOT / "tests/files"))
    from fake_llm import FakeLlmServer, say
    from files_tools import library_root, service
    from llm_harness import env_for
    from test_wiki_generate import ATTENDANCE, plan_reply, upload_source, write_reply

    with service(monkeypatch, tmp_path) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        paths = [upload_source(client, library_id, "attendance.md", ATTENDANCE)]
        directory = client.app.state.libraries.get(library_id).path
    plan = tmp_path / "plan.json"
    plan.write_text(plan_reply(paths), encoding="utf-8")
    out = tmp_path / "out"
    cmd = [sys.executable, str(REPLAY), library_root(tmp_path), library_id, plan, out]
    with FakeLlmServer() as server:
        server.script.append(
            say(
                {
                    "choices": [
                        {
                            "message": {"content": write_reply(paths)},
                            "finish_reason": "length" if truncated else "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            )
        )
        env = dict(PATH=os.environ["PATH"], HOME=str(tmp_path), LC_ALL="C", **env_for(server))
        proc = subprocess.run(cmd, env=env, capture_output=True, encoding="utf-8", timeout=30)
        report = json.loads((out / "report.json").read_text())
        assert report["model_calls"] == len(server.received) == 1
        assert report["usage"]["input_tokens"] == 10 and report["usage"]["output_tokens"] == 5
        assert server.received[0]["body"]["reasoning_effort"] == "low"
        assert server.received[0]["body"]["max_tokens"] == 16384
        run = read_run(out, report["run_id"])
        assert run["commit"] == report["commit"]
        if truncated:
            assert proc.returncode != 0
            assert report["published"] is False and report["articles"] == []
            assert report["failure_detail"] == "finish_reason is 'length'"
            assert [call["outcome"] for call in run["calls"]] == ["replayed", "failed"]
            return
        assert proc.returncode == 0, proc.stderr
        assert report["published"] is True and len(report["articles"]) == 1
        assert report["articles"][0]["action"] == "create"
        article = directory / report["articles"][0]["path"]
        assert "全职员工每天工作八小时" in article.read_text(encoding="utf-8")
        assert (
            subprocess.check_output(["git", "-C", directory, "rev-parse", "HEAD"], text=True).strip()
            == report["commit"]
        )
        assert [call["outcome"] for call in run["calls"]] == ["replayed", "ok"]
        # No new source on this pass, so the old article must not turn it into a success.
        again = subprocess.run(cmd, env=env, capture_output=True, timeout=30)
        assert again.returncode != 0
        assert not json.loads((out / "report.json").read_text())["articles"]
        assert len(server.received) == 1
