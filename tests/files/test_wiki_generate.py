"""The compile of the Wiki over ``files`` (LL-L4b-2 #141), the main path with a scripted model.

No real model is called: one object answers per ``label``, as the design asks the tests to do.
"""

import hashlib
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fake_llm import FakeLlmServer, say
from files_tools import service
from llm_harness import env_for, model_for

from lore_library import files_compile, frontmatter
from lore_library.citations import check_citation
from lore_library.knowledge.llm import ModelError, ModelResponse
from lore_library.runtime_locks import LOCKS
from lore_library.source_view import show_ranges

ATTENDANCE = "全职员工每个工作日工作八小时。\n\n加班每天不超过两小时。\n"
OVERTIME = "加班需要部门负责人批准。\n"
SLUG = "attendance-policy"


def reading_reply(prompt):
    for line in prompt.splitlines():
        number, _, quote = line.partition("|")
        if quote.strip():
            return json.dumps([{"kind": "claim", "line": int(number[1:]), "quote": quote}])
    return "[]"


class ScriptedModel:
    """The model of the test: one written answer per ``label``, and the labels of every call.

    ``hand`` holds one callable per label, run before the reply is given: it is how a test edits
    the library while the compile is running. Every prompt is kept under its label.
    """

    def __init__(self, replies, hand=None):
        self.settings = SimpleNamespace(model="scripted", base_url="local", variant="", output_limit=16000)
        self.replies = dict(replies)
        self.labels = []
        self.prompts = {}
        self.hand = dict(hand or {})

    def complete(self, request):
        self.labels.append(request.label)
        self.prompts[request.label] = request.prompt
        action = self.hand.get(request.label)
        if action is not None:
            action()
        if request.label == "read-source" and request.label not in self.replies:
            text = reading_reply(request.prompt)
        else:
            text = self.replies[request.label]
        return ModelResponse(
            text=text,
            usage={"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 0, "cached_tokens": None},
            record={"label": request.label, "outcome": "ok"},
        )


class ErroringModel:
    """The model that fails every call the way ``HttpModel`` does after the retries: one
    ``ModelError`` with the record of the failed call."""

    def __init__(self, code, detail="the provider said no"):
        self.code = code
        self.detail = detail
        self.labels = []

    def complete(self, request):
        self.labels.append(request.label)
        raise ModelError(
            self.code,
            self.detail,
            record={
                "label": request.label,
                "outcome": "failed",
                "error": {"code": self.code, "detail": self.detail},
            },
        )


@pytest.fixture
def compiled(tmp_path, monkeypatch):
    """A service with a library of two sources, and the model that writes one article from them."""
    model = ScriptedModel({})
    with service(monkeypatch, tmp_path, model=model) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        assert made.status_code == 201
        library_id = made.json()["id"]

        def upload(name, body):
            answer = client.post(
                f"/v1/libraries/{library_id}/sources",
                params={"filename": name},
                content=body.encode("utf-8"),
                headers={"Content-Type": "application/octet-stream"},
            )
            assert answer.status_code == 201
            return answer.json()["path"]

        paths = [upload("attendance.md", ATTENDANCE), upload("overtime.md", OVERTIME)]
        yield client, library_id, model, paths


def plan_reply(paths):
    return json.dumps(
        {
            "articles": [
                {
                    "slug": SLUG,
                    "action": "create",
                    "title": "考勤制度",
                    "category": "reference",
                    "sources": list(paths),
                    "reason": "新入库的来源，没有文章覆盖它",
                }
            ],
            "drop": [],
            "not_covered": [],
        },
        ensure_ascii=False,
    )


def write_reply(paths, *, quote_ok=True, see_also=()):
    citations = [
        {
            "key": "k1",
            "path": paths[0],
            "start_line": 1,
            "end_line": 1,
            "quote": "全职员工每个工作日工作八小时。" if quote_ok else "这句引文不在来源里。",
        }
    ]
    if len(paths) > 1:
        citations.append(
            {
                "key": "k2",
                "path": paths[1],
                "start_line": 1,
                "end_line": 1,
                "quote": "加班需要部门负责人批准。",
            }
        )
    if len(paths) > 2:
        citations.append(
            {"key": "k3", "path": paths[2], "start_line": 1, "end_line": 1, "quote": "请假要提前一天申请。"}
        )
    body = "全职员工每天工作八小时。[^k1]\n"
    if len(paths) > 1:
        body += "\n加班需要部门负责人批准。[^k2]\n"
    if len(paths) > 2:
        body += "\n请假要提前一天申请。[^k3]\n"
    return json.dumps(
        {
            "title": "考勤制度",
            "summary": "全职员工的工作时间、请假和加班规定。",
            "body": body,
            "citations": citations,
            "tags": ["hr"],
            "aliases": ["考勤管理办法"],
            "confidence": "high",
            "volatility": "cold",
            "see_also": list(see_also),
            "source_notes": [{"path": paths[0], "note": "工作时间的规定"}],
            "relations": [],
        },
        ensure_ascii=False,
    )


def generate(client, library_id, scope=None):
    body = {"scope": scope} if scope else {}
    return client.post(f"/v1/libraries/{library_id}/wiki/generate", json=body)


def upload_source(client, library_id, name, body):
    answer = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": name},
        content=body.encode("utf-8"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert answer.status_code == 201
    return answer.json()["path"]


def http_reply(content, finish="stop", reasoning=None):
    """The body of a reply of the fake HTTP endpoint, one choice."""
    message = {"content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return say(
        {
            "choices": [{"message": message, "finish_reason": finish}],
            "model": "glm-5.4",
        }
    )


def reading_texts():
    return [reading_reply("L1|" + text.splitlines()[0]) for text in (ATTENDANCE, OVERTIME)]


def reading_responses():
    return [http_reply(text) for text in reading_texts()]


@contextmanager
def http_compiled(monkeypatch, tmp_path, **env):
    """A service with a library of two sources whose compile calls an ``HttpModel`` aimed at the
    fake HTTP endpoint. ``env`` changes the model settings; replies are appended to
    ``server.script`` once the paths of the uploaded sources are known."""
    with FakeLlmServer() as server:
        model = model_for(server, env=env_for(server, **env), sleep=lambda seconds: None)
        with service(monkeypatch, tmp_path, model=model) as client:
            made = client.post("/v1/libraries", json={"name": "attendance"})
            assert made.status_code == 201
            library_id = made.json()["id"]
            paths = [
                upload_source(client, library_id, "attendance.md", ATTENDANCE),
                upload_source(client, library_id, "overtime.md", OVERTIME),
            ]
            yield client, library_id, server, paths


def test_the_main_path_compiles_two_sources_into_one_article(compiled):
    client, library_id, model, paths = compiled
    revision_before = client.get(f"/v1/libraries/{library_id}").json()["revision"]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["model_calls"] == 4
    assert model.labels == ["read-source", "read-source", "plan", f"write:{SLUG}"]
    assert report["articles"] == [
        {
            "slug": SLUG,
            "action": "create",
            "path": f"wiki/references/{SLUG}.md",
            "attempts": 1,
            "citations": 2,
            "relations": 0,
        }
    ]
    library = client.app.state.libraries.get(library_id)
    assert library.revision() == revision_before + 1
    article = library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")
    assert "title: " in article and "sources:" in article
    assert "[^k1]: " in article and "[^k2]: " in article  # the definitions, after the body
    assert "## Sources" in article and "raw/articles" in article
    assert "verified" not in article  # nobody has verified it
    # The record of the run is written beside the report, with the calls of the model.
    assert report["run_id"]
    run = json.loads(
        (client.app.state.settings.runtime_dir / "runs" / f"compile-{report['run_id']}.json").read_text(
            encoding="utf-8"
        )
    )
    assert run["kind"] == "compile" and len(run["calls"]) == 4


def test_a_second_compile_has_nothing_to_do(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True
    model.replies = {}  # any call would fail the test loudly

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["published"] is False
    assert report["model_calls"] == 0
    assert report["survey"] == {"uncovered": 0, "flagged": 0, "stale": 0}


def test_a_citation_that_does_not_verify_is_repaired_once(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": write_reply(paths, quote_ok=False),
        f"write:{SLUG}:repair": write_reply(paths),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    assert model.labels == ["read-source", "read-source", "plan", f"write:{SLUG}", f"write:{SLUG}:repair"]


def test_the_write_prompt_says_how_to_turn_shown_lines_into_a_quote(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    assert generate(client, library_id).json()["published"] is True

    prompt = model.prompts[f"write:{SLUG}"]
    assert "只写 L<行号>| 后面的内容，不要带 L<行号>| 前缀" in prompt
    assert "quote 是 start_line 到 end_line 里连续的一段原文" in prompt
    assert "quote 必须从给出的 L<行号>| 行逐字照抄，覆盖 start_line 到 end_line 里连续的一段" in prompt
    assert "不要截断跨行句子或只取其中部分行" in prompt
    assert "PDF 断行处保留来源里的行尾连字符原样，不要去掉、添加连字符或合并断词" in prompt
    assert "遇到 ## Page N 页面标记等中间行" in prompt
    assert "要么把该行原样包含在 quote 里，要么把引用缩到不含标记的连续一段" in prompt
    assert "不要跳过中间行拼接" in prompt
    assert "回复必须是合法 JSON；字符串里的换行写成转义 \\n，不要直接放原始换行" in prompt


def test_the_repair_prompt_keeps_the_quote_rules_and_the_not_found_hint(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": write_reply(paths, quote_ok=False),
        f"write:{SLUG}:repair": write_reply(paths),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    rules = [
        "回复必须是合法 JSON；字符串里的换行写成转义 \\n，不要直接放原始换行",
        "quote 必须从给出的 L<行号>| 行逐字照抄，覆盖 start_line 到 end_line 里连续的一段",
        "不要截断跨行句子或只取其中部分行",
        "PDF 断行处保留来源里的行尾连字符原样，不要去掉、添加连字符或合并断词",
        "遇到 ## Page N 页面标记等中间行",
        "要么把该行原样包含在 quote 里，要么把引用缩到不含标记的连续一段",
        "不要跳过中间行拼接",
    ]
    for rule in rules:
        assert rule in repair_prompt
    hint = repair_prompt.split("# 错误清单", 1)[1]
    assert "quote 在来源正文里找不到，逐字照抄来源里的原文，不要改字或漏字" in hint
    for rule in rules[1:]:
        assert rule in hint


def test_a_quote_that_drops_the_line_break_hyphen_is_refused_and_told_why(compiled):
    client, library_id, model, paths = compiled
    paper = upload_source(client, library_id, "paper.md", "PDF 断行保留 perfor-\nmance 这个词。\n")
    plan = json.loads(plan_reply([paper]))
    plan["not_covered"] = [{"path": path, "reason": "先不覆盖"} for path in paths]
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": one_article_reply(
            paper, "PDF 断行保留 performance 这个词。", start_line=1, end_line=2
        ),
        f"write:{SLUG}:repair": one_article_reply(
            paper, "PDF 断行保留 perfor-\nmance 这个词。", start_line=1, end_line=2
        ),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "k1: quote_not_found，the quote is not in the cited lines" in repair_prompt
    assert "PDF 断行处保留来源里的行尾连字符原样" in repair_prompt.split("# 错误清单", 1)[1]


def test_a_quote_that_skips_a_page_marker_is_refused_and_told_why(compiled):
    client, library_id, model, paths = compiled
    pages = upload_source(
        client,
        library_id,
        "report.md",
        "## Page 1\n第一页的规定。\n## Page 2\n第二页的规定。\n",
    )
    plan = json.loads(plan_reply([pages]))
    plan["not_covered"] = [{"path": path, "reason": "先不覆盖"} for path in paths]
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": one_article_reply(pages, "第一页的规定。第二页的规定。", start_line=2, end_line=4),
        f"write:{SLUG}:repair": one_article_reply(
            pages, "第一页的规定。## Page 2 第二页的规定。", start_line=2, end_line=4
        ),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "k1: quote_not_found，the quote is not in the cited lines" in repair_prompt
    hint = repair_prompt.split("# 错误清单", 1)[1]
    assert "遇到 ## Page N 页面标记等中间行" in hint
    assert "不要跳过中间行拼接" in hint


def test_a_quote_whose_line_is_off_by_one_is_repaired_with_the_line_it_is_on(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": one_article_reply(
            paths[0], "全职员工每个工作日工作八小时。", body="八小时工作制。[^k1]\n", start_line=2
        ),
        f"write:{SLUG}:repair": write_reply(paths),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "k1: quote_not_found，the quote is not in the cited lines；" in repair_prompt
    assert "这条 quote 实际在来源正文的 L1（回复里标的是 L2–L2）" in repair_prompt
    assert "按上面来源的 L<行号>| 重新对照行号和 quote" in repair_prompt


def test_a_quote_that_skips_a_line_is_repaired_with_the_lines_it_lies_on(compiled):
    client, library_id, model, paths = compiled
    rules = upload_source(
        client, library_id, "rules.md", "第一条 考勤制度。\n第二条 中间的一行。\n第三条 加班规定。\n"
    )
    plan = json.loads(plan_reply([rules]))
    plan["not_covered"] = [
        {"path": paths[0], "reason": "先不覆盖"},
        {"path": paths[1], "reason": "先不覆盖"},
    ]
    whole = "第一条 考勤制度。\n第二条 中间的一行。\n第三条 加班规定。"
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": one_article_reply(
            rules,
            "第一条 考勤制度。\n第三条 加班规定。",
            body="考勤与加班。[^k1]\n",
            start_line=1,
            end_line=3,
        ),
        f"write:{SLUG}:repair": one_article_reply(
            rules, whole, body="考勤与加班。[^k1]\n", start_line=1, end_line=3
        ),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "这条 quote 不是连续的一段原文：它的各行分别出现在 L1、L3" in repair_prompt
    assert "quote 必须是 start_line 到 end_line 里连续的一段原文" in repair_prompt


def test_a_quote_with_l_line_labels_is_repaired_by_dropping_them(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": one_article_reply(
            paths[0], "L1|全职员工每个工作日工作八小时。", body="八小时工作制。[^k1]\n"
        ),
        f"write:{SLUG}:repair": write_reply(paths),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    repair_prompt = model.prompts[f"write:{SLUG}:repair"]
    assert "这条 quote 实际在来源正文的 L1（回复里标的是 L1–L1）" in repair_prompt
    assert "quote 里不要带 L<行号>| 前缀，只写行号后面的原文" in repair_prompt


def test_a_citation_names_body_lines_after_the_lore_front_matter(compiled):
    client, library_id, model, paths = compiled
    rules = upload_source(
        client, library_id, "rules.md", "第一条 考勤制度。\n第二条 中间的一行。\n第三条 加班规定。\n"
    )
    plan = json.loads(plan_reply([rules]))
    plan["not_covered"] = [
        {"path": paths[0], "reason": "先不覆盖"},
        {"path": paths[1], "reason": "先不覆盖"},
    ]
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": one_article_reply(
            rules, "第三条 加班规定。", body="加班规定。[^k1]\n", start_line=3, end_line=3
        ),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 1
    library = client.app.state.libraries.get(library_id)
    assert library.read_source(rules).line_offset > 0  # the lore front matter is above the body


def test_a_citation_that_never_verifies_leaves_the_article_out(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": write_reply(paths, quote_ok=False),
        f"write:{SLUG}:repair": write_reply(paths, quote_ok=False),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "none-accepted"
    assert report["not_accepted"][0]["errors"][0]["key"] == "k1"


def test_a_plan_that_is_not_valid_is_answered_as_failed(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["category"] = "essay"
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"][0]["path"] == "articles[0].category"
    assert report["errors"][0]["code"] == "invalid-category"


def test_a_see_also_that_names_no_article_is_taken_out_and_said(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": write_reply(
            paths, see_also=[{"slug": "no-such-article", "note": "别的文章", "back_note": "反过来"}]
        ),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert any(note["code"] == "see-also-missing" for note in report["notes"])
    library = client.app.state.libraries.get(library_id)
    assert "## See Also" not in library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")


def test_a_compile_while_one_is_running_is_answered_busy(compiled):
    client, library_id, model, paths = compiled
    with LOCKS["model"]:
        answer = generate(client, library_id)

    assert answer.status_code == 503
    assert answer.json()["title"] == "Runtime busy"


def test_a_scope_that_is_not_one_of_the_two_is_refused(compiled):
    client, library_id, model, paths = compiled

    assert generate(client, library_id, scope="both").status_code == 422


def test_an_update_keeps_what_a_hand_added(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True
    library = client.app.state.libraries.get(library_id)
    path = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(path).decode("utf-8")
    from lore_library import frontmatter

    created = frontmatter.load(frontmatter.split(text)[0])["created"]
    library.apply(
        {path: frontmatter.replace(text, {"hand_added": "由手加"}).encode("utf-8")}, "ingest", "a hand edit"
    )
    third = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content="请假要提前一天申请。\n".encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    all_paths = [*paths, third.json()["path"]]
    plan = json.loads(plan_reply(all_paths))
    plan["articles"][0]["action"] = "update"
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False), f"write:{SLUG}": write_reply(all_paths)}

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    fields = frontmatter.load(frontmatter.split(library.read_bytes(path).decode("utf-8"))[0])
    assert fields["created"] == created  # the day it was made is kept
    assert fields["hand_added"] == "由手加"  # what a hand added stays, in its place
    assert len(fields["sources"]) == 3
    assert "verified" not in fields  # the verification of a hand does not carry over


def test_a_see_also_is_answered_with_a_backlink(compiled):
    client, library_id, model, paths = compiled
    plan = {
        "articles": [
            {
                "slug": SLUG,
                "action": "create",
                "title": "考勤制度",
                "category": "reference",
                "sources": [paths[0]],
                "reason": "新来源",
            },
            {
                "slug": "overtime-rules",
                "action": "create",
                "title": "加班规定",
                "category": "reference",
                "sources": [paths[1]],
                "reason": "新来源",
            },
        ],
        "drop": [],
        "not_covered": [],
    }
    overtime_reply = json.dumps(
        {
            "title": "加班规定",
            "summary": "加班的批准和时长。",
            "body": "加班需要部门负责人批准。[^k1]\n",
            "citations": [
                {
                    "key": "k1",
                    "path": paths[1],
                    "start_line": 1,
                    "end_line": 1,
                    "quote": "加班需要部门负责人批准。",
                }
            ],
            "tags": [],
            "aliases": [],
            "confidence": "high",
            "volatility": "warm",
            "see_also": [],
            "source_notes": [],
            "relations": [],
        },
        ensure_ascii=False,
    )
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(
            paths[:1], see_also=[{"slug": "overtime-rules", "note": "加班", "back_note": "考勤的规定"}]
        ),
        "write:overtime-rules": overtime_reply,
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert len(report["articles"]) == 2
    library = client.app.state.libraries.get(library_id)
    other = library.read_bytes("wiki/references/overtime-rules.md").decode("utf-8")
    assert "## See Also" in other and "[[attendance-policy|考勤的规定]]" in other


def test_remove_links_to_deleted():
    from lore_library.files_compile import remove_links_to_deleted

    text = (
        "---\ntitle: 考勤制度\n---\n\n八小时。[^k1]\n\n"
        "见 [[overtime|加班]] ([加班](../topics/overtime.md))。\n"
        "又见 [[overtime]] 和 [考勤](../../raw/articles/a.md)。\n\n"
        '[^k1]: "八小时。"—[考勤](../../raw/articles/a.md#L1)\n\n'
        "## See Also\n\n- [[overtime|加班]] ([加班](../topics/overtime.md)) — 时长\n- [[other|别的]]\n"
    )
    cleaned = remove_links_to_deleted(text, {"overtime"})
    assert "[[overtime" not in cleaned
    assert "加班。$NOPE" not in cleaned  # nothing is made up here; the line holds the name alone
    assert "见 加班。" in cleaned
    assert "又见 overtime 和 [考勤](../../raw/articles/a.md)。" in cleaned
    assert "[^k1]: " in cleaned  # the footnote definition is not touched
    assert "- [[other|别的]]" in cleaned  # the line of a link that stays is kept
    assert "## See Also" in cleaned  # one line is left, so the section stays
    emptied = remove_links_to_deleted(text.replace("- [[other|别的]]\n", ""), {"overtime"})
    assert "## See Also" not in emptied  # nothing is left, so the title goes with it


# -- what changed while the compile ran (the ``skipped`` of the release) ------------------------


def overwrite(library, path, body):
    """A hand edit of the library while the compile runs, uncommitted: the second ``sync`` of the
    release commits it, and the digest the survey took no longer matches."""
    (library.path / path).write_text(body, encoding="utf-8")


def test_a_raw_file_changed_during_the_compile_skips_its_article(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    plan = two_article_plan(paths)
    model.hand = {f"write:{SLUG}": lambda: overwrite(library, paths[0], "考勤制度在编译期间被整个换掉了。\n")}
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": one_article_reply(paths[0], "考勤制度在编译期间被整个换掉了。"),
        "write:overtime-rules": one_article_reply(paths[1], "加班需要部门负责人批准。"),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "partial"
    assert report["published"] is True
    assert report["skipped"] == [{"slug": SLUG, "code": "changed-during-compile", "path": paths[0]}]
    assert [item["slug"] for item in report["articles"]] == ["overtime-rules"]
    assert not (library.path / f"wiki/references/{SLUG}.md").exists()  # the skipped one is not written


def test_an_article_changed_during_the_compile_is_skipped(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True
    library = client.app.state.libraries.get(library_id)
    path = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(path).decode("utf-8")
    library.apply(
        {path: frontmatter.replace(text, {"lore_needs_recompile": "true"}).encode("utf-8")},
        "ingest",
        "a hand edit",
    )
    third = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content="请假要提前一天申请。\n".encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    leave = third.json()["path"]
    plan = json.loads(plan_reply([*paths, leave]))
    plan["articles"][0]["action"] = "update"
    plan["articles"][0]["sources"] = [paths[0]]
    plan["not_covered"] = [
        {"path": paths[1], "reason": "不要动它"},
        {"path": leave, "reason": "不要动它"},
    ]
    model.hand = {f"write:{SLUG}": lambda: overwrite(library, path, text + "\n手改的一行。\n")}
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False), f"write:{SLUG}": write_reply([paths[0]])}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"  # the one planned article was skipped: nothing was published
    assert report["failure_reason"] == "none-accepted"
    assert report["skipped"] == [{"slug": SLUG, "code": "changed-during-compile", "path": path}]
    assert "手改的一行" in library.read_bytes(path).decode("utf-8")  # the hand edit is not overwritten


def test_a_file_at_the_create_path_blocks_the_article(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    model.hand = {f"write:{SLUG}": lambda: overwrite(library, f"wiki/references/{SLUG}.md", "有人先写了。\n")}
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "none-accepted"
    assert report["skipped"] == [
        {"slug": SLUG, "code": "changed-during-compile", "path": f"wiki/references/{SLUG}.md"}
    ]
    assert "有人先写了。" in library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")


def test_a_source_added_during_the_compile_hurts_nothing(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    model.hand = {
        f"write:{SLUG}": lambda: overwrite(library, "raw/articles/late.md", "编译期间入库的一份来源。\n")
    }
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["skipped"] == []


# -- one article of several that never passes ---------------------------------------------------


def two_article_plan(paths):
    return {
        "articles": [
            {
                "slug": SLUG,
                "action": "create",
                "title": "考勤制度",
                "category": "reference",
                "sources": [paths[0]],
                "reason": "新来源",
            },
            {
                "slug": "overtime-rules",
                "action": "create",
                "title": "加班规定",
                "category": "reference",
                "sources": [paths[1]],
                "reason": "新来源",
            },
        ],
        "drop": [],
        "not_covered": [],
    }


def one_article_reply(
    path, quote, title="加班规定", summary="加班的批准。", body=None, start_line=1, end_line=None
):
    return json.dumps(
        {
            "title": title,
            "summary": summary,
            "body": body or "加班需要部门负责人批准。[^k1]\n",
            "citations": [
                {
                    "key": "k1",
                    "path": path,
                    "start_line": start_line,
                    "end_line": start_line if end_line is None else end_line,
                    "quote": quote,
                }
            ],
            "tags": [],
            "aliases": [],
            "confidence": "high",
            "volatility": "warm",
            "see_also": [],
            "source_notes": [],
            "relations": [],
        },
        ensure_ascii=False,
    )


@pytest.fixture
def table_writer(compiled):
    from test_pdf_extract import SONG, pdf, text

    client, library_id, _, paths = compiled
    header = "项目 2024年 2025年"
    row = "营业收入 100 120"
    hidden = "未展示明细 300 400"
    data = pdf(text((72, SONG, [header, hidden])), text((72, SONG, [row, hidden])))
    response = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "table.pdf"},
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 201
    path = response.json()["path"]
    library = library_of(client, library_id)
    source = library.read_source(path)
    planned = json.loads(plan_reply([path]))["articles"][0]
    records = {record["path"]: record for record in library.sources()}
    shown = show_ranges(source, [(5, 5), (2, 2), (4, 5)], 100)
    assert shown == f"L2|{header}\nL4|## Page 2\nL5|{row}\n"

    def write(first, repair):
        prompts = []

        def call(label, system, prompt, **kwargs):
            prompts.append(prompt)
            return first if len(prompts) == 1 else repair

        result = files_compile._write_article(
            library, planned, {}, records, {path: shown}, {SLUG: "reference"}, call, "", "", {}
        )
        assert len(prompts) == result["attempts"]
        for prompt in prompts:
            assert shown in prompt
            assert "L3|" not in prompt and "L6|" not in prompt
            assert hidden not in prompt
        return result, prompts

    return write, source, paths[1], header, row, hidden


def test_shown_table_header_and_row_keep_original_pages(table_writer):
    write, source, _, header, row, _ = table_writer
    reply = json.loads(one_article_reply(source.path, header, start_line=2))
    reply["body"] += "营业收入为120。[^k2]\n"
    reply["citations"].append(
        {"key": "k2", "path": source.path, "start_line": 4, "end_line": 5, "quote": f"## Page 2 {row}"}
    )
    result, _ = write(json.dumps(reply), "")
    assert result["ok"] and result["attempts"] == 1
    citations = result["article"].citations
    assert [(c.path, c.start_line, c.end_line) for c in citations] == [
        (source.path, 2, 2),
        (source.path, 4, 5),
    ]
    assert [check_citation(c, source).page for c in citations] == [1, 2]


@pytest.mark.parametrize("case", ["hidden", "gap", "wide_range", "other_path"])
def test_unshown_citations_fail_on_both_attempts(table_writer, case):
    write, source, other, header, row, hidden = table_writer
    reply = {
        "hidden": one_article_reply(source.path, hidden, start_line=3),
        "gap": one_article_reply(source.path, f"{header} {row}", start_line=2, end_line=5),
        "wide_range": one_article_reply(source.path, header, start_line=2, end_line=5),
        "other_path": one_article_reply(other, OVERTIME),
    }[case]
    result, prompts = write(reply, reply)
    assert not result["ok"] and result["attempts"] == 2
    code = "quote_not_found" if case == "gap" else "lines_not_shown"
    assert [error["code"] for error in result["errors"]] == [code]
    assert code in prompts[1].split("# 错误清单", 1)[1]


@pytest.mark.parametrize("visible", [True, False])
def test_repair_locates_only_shown_lines(table_writer, visible):
    write, source, _, _, row, hidden = table_writer
    first = one_article_reply(source.path, row if visible else hidden, start_line=2)
    result, prompts = write(first, one_article_reply(source.path, row, start_line=5))
    assert result["ok"] and result["attempts"] == 2
    assert result["article"].citations[0].start_line == 5
    hint = prompts[1].split("# 错误清单", 1)[1]
    assert "L3" not in hint and "L6" not in hint
    assert ("实际在来源正文的 L5" in hint) == visible


@pytest.mark.parametrize("case", ["path", "key", "line"])
def test_excerpt_repair_hides_rejected_details(table_writer, case):
    write, source, _, _, row, hidden = table_writer
    first = json.loads(one_article_reply(source.path, row, start_line=5))
    citation = first["citations"][0]
    if case == "path":
        citation["path"] = f"../{hidden}"
    elif case == "key":
        citation["key"] = hidden
        first["body"] = f"营业收入为120。[^{hidden}]"
    else:
        citation.update(start_line=3, end_line=3)

    result, prompts = write(json.dumps(first), one_article_reply(source.path, row, start_line=5))
    assert result["ok"] and result["attempts"] == 2
    assert result["article"].citations[0].start_line == 5
    assert "L3" not in prompts[1]
    if case == "line":
        assert "实际在来源正文的 L5" in prompts[1]


def test_malformed_reply_cannot_echo_hidden_text_or_bypass_the_scope(table_writer):
    write, source, _, _, _, hidden = table_writer
    result, _ = write(hidden, one_article_reply(source.path, hidden, start_line=6))
    assert not result["ok"] and result["attempts"] == 2
    assert result["errors"][0]["code"] == "lines_not_shown"


def test_one_article_that_never_passes_leaves_the_others_published(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": json.dumps(two_article_plan(paths), ensure_ascii=False),
        f"write:{SLUG}": write_reply([paths[0]]),
        "write:overtime-rules": one_article_reply(paths[1], "这句引文不在来源里。"),
        "write:overtime-rules:repair": one_article_reply(paths[1], "还是不对的一句。"),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "partial"
    assert report["published"] is True
    assert [item["slug"] for item in report["articles"]] == [SLUG]
    refused = report["not_accepted"][0]
    assert refused["slug"] == "overtime-rules"
    assert refused["attempts"] == 2  # one write and one repair, never three
    assert refused["errors"][0]["key"] == "k1"


# -- a reply that is not a JSON object is asked once more ---------------------------------------


def test_a_plan_that_is_not_json_is_asked_once_more(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": "我想一想——这不是一个 JSON 对象。",
        "plan:retry": plan_reply(paths),
        f"write:{SLUG}": write_reply(paths),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert model.labels[:4] == ["read-source", "read-source", "plan", "plan:retry"]


def test_a_write_that_is_not_json_is_asked_once_more(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": "以下是文章：不是 JSON。",
        f"write:{SLUG}:repair": write_reply(paths),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["articles"][0]["attempts"] == 2
    assert model.labels == ["read-source", "read-source", "plan", f"write:{SLUG}", f"write:{SLUG}:repair"]


def test_a_write_that_is_never_json_leaves_the_article_out(compiled):
    client, library_id, model, paths = compiled
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": "不是 JSON。",
        f"write:{SLUG}:repair": "还不是 JSON。",
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "none-accepted"
    assert report["not_accepted"][0]["attempts"] == 2
    assert report["not_accepted"][0]["errors"][0]["code"] == "invalid_output"


# -- the faults of a plan, one code each --------------------------------------------------------


def test_a_plan_that_misses_a_source_is_refused(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["sources"] = [paths[0]]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["failure_reason"] == "compile-plan-invalid"
    assert {"path": "not_covered", "code": "uncovered-source-missing", "detail": paths[1]} in report["errors"]


def test_a_plan_that_misspells_a_source_path_names_the_item_and_the_path(compiled):
    client, library_id, model, paths = compiled
    wrong = "raw/articles/attandance.md"
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["sources"] = [paths[0], wrong]
    plan["not_covered"] = [{"path": paths[1], "reason": "先不覆盖"}]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}
    revision = client.get(f"/v1/libraries/{library_id}").json()["revision"]

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"] == [{"path": "articles[0].sources", "code": "source-not-found", "detail": wrong}]
    detail = report["failure_detail"]
    assert "articles[0].sources" in detail
    assert "考勤制度" in detail
    assert wrong in detail
    assert client.get(f"/v1/libraries/{library_id}").json()["revision"] == revision
    assert client.get(f"/v1/libraries/{library_id}/wiki").json()["items"] == []


def test_an_item_of_not_covered_whose_path_is_not_a_string_refuses_the_plan(compiled):
    """A path that is a list cannot even join the set of covered paths: the plan is refused by
    name, not a 500 with the model's answer lost."""
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"] = []
    plan["not_covered"] = [{"path": [paths[0]], "reason": "无关"}]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    faulted = [error for error in report["errors"] if error["path"] == "not_covered[0]"]
    assert len(faulted) == 1
    assert faulted[0]["code"] == "invalid-plan"
    assert str(paths[0]) in faulted[0]["detail"]


def test_an_item_of_not_covered_without_a_reason_refuses_the_plan(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"] = []
    plan["not_covered"] = [{"path": paths[0]}]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    assert any(
        error["path"] == "not_covered[0]" and error["code"] == "invalid-plan" for error in report["errors"]
    )


def test_an_item_of_not_covered_that_is_not_an_object_refuses_the_plan(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"] = []
    plan["not_covered"] = [paths[0]]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    assert any(
        error["path"] == "not_covered[0]" and error["code"] == "invalid-plan" for error in report["errors"]
    )


def test_a_create_of_a_slug_that_is_taken_is_refused(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True
    third = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content="请假要提前一天申请。\n".encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    leave = third.json()["path"]
    plan = {
        "articles": [
            {
                "slug": SLUG,
                "action": "create",
                "title": "考勤制度",
                "category": "reference",
                "sources": [leave],
                "reason": "再有",
            },
        ],
        "drop": [],
        "not_covered": [],
    }
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["failure_reason"] == "compile-plan-invalid"
    assert {
        "path": "articles[0].slug",
        "code": "slug-exists",
        "detail": SLUG,
    } in report["errors"]


def test_a_plan_with_an_unusable_slug_is_refused(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["slug"] = "Bad Slug!"
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["errors"][0]["code"] == "invalid-slug"
    assert report["errors"][0]["path"] == "articles[0].slug"


def test_a_plan_with_a_slug_twice_is_refused(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"].append(dict(plan["articles"][0]))
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert {"path": "articles[1].slug", "code": "duplicate-slug", "detail": SLUG} in report["errors"]


def test_a_plan_with_no_sources_is_refused(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["sources"] = []
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert {"path": "articles[0].sources", "code": "empty-sources"} in [
        {"path": error["path"], "code": error["code"]} for error in report["errors"]
    ]


def test_a_plan_that_misses_a_flagged_article_is_refused(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True
    library = client.app.state.libraries.get(library_id)
    path = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(path).decode("utf-8")
    library.apply(
        {path: frontmatter.replace(text, {"lore_needs_recompile": "true"}).encode("utf-8")},
        "ingest",
        "a hand edit",
    )
    third = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content="请假要提前一天申请。\n".encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    leave = third.json()["path"]
    plan = {
        "articles": [
            {
                "slug": "leave-notes",
                "action": "create",
                "title": "请假",
                "category": "reference",
                "sources": [leave],
                "reason": "新来源",
            },
        ],
        "drop": [],
        "not_covered": [],
    }
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["failure_reason"] == "compile-plan-invalid"
    assert {"path": "articles", "code": "flagged-article-missing", "detail": SLUG} in report["errors"]


def shown_chars_of(library, paths):
    """The characters of the sources as the write puts them into the prompt: ``L<n>|`` per line."""
    total = 0
    for path in paths:
        body = library.read_source(path).body
        lines = body.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        total += sum(len(f"L{number}|{line}\n") for number, line in enumerate(lines, start=1))
    return total


def test_sources_over_the_limit_are_refused_at_the_edge(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    size = shown_chars_of(library, paths)
    plan = plan_reply(paths)
    model.replies = {"plan": plan, f"write:{SLUG}": write_reply(paths)}

    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(size - 1))
    report = generate(client, library_id).json()
    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"][0]["code"] == "input-too-large"
    assert report["errors"][0]["path"] == "articles[0].sources"

    # The limit at exactly the size of the sources passes, and the compile goes on to publish.
    model.replies = {"plan": plan, f"write:{SLUG}": write_reply(paths)}
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(size))
    assert generate(client, library_id).json()["status"] == "completed"


def body_lines(library, path):
    body = library.read_source(path).body
    lines = body.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def test_an_over_limit_report_says_which_source_by_how_much_and_what_to_do(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    s1, s2 = shown_chars_of(library, [paths[0]]), shown_chars_of(library, [paths[1]])
    limit = max(s1, s2)  # neither one alone is over it; the two together are
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(limit))
    model.replies = {"plan": plan_reply(paths)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    total = s1 + s2
    assert {
        "path": "articles[0].sources",
        "code": "input-too-large",
        "detail": f"{SLUG}: {total} characters",
    } in report["errors"]
    detail = report["failure_detail"]
    assert "articles[0]" in detail and SLUG in detail and "考勤制度" in detail
    assert str(total) in detail and str(limit) in detail and str(total - limit) in detail
    for path, size in ((paths[0], s1), (paths[1], s2)):
        lines = body_lines(library, path)
        assert f"- {path}：{size} 个字符（{len(lines)} 行）" in detail
    bigger, smaller = (paths[0], paths[1]) if s1 > s2 else (paths[1], paths[0])
    assert detail.index(f"- {bigger}：") < detail.index(f"- {smaller}：")  # from large to small
    assert "没有哪一份单独超过" in detail
    assert "一份就超过上限" not in detail
    assert "。。" not in detail and "。；" not in detail and "。，" not in detail
    assert report["model_calls"] == 3


def test_an_over_limit_report_names_a_source_that_alone_is_over(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    s1, s2 = shown_chars_of(library, [paths[0]]), shown_chars_of(library, [paths[1]])
    big = paths[0] if s1 > s2 else paths[1]
    if s1 == s2:  # the fixture does not promise which one is bigger; make one bigger here
        body = library.read_source(paths[1]).body
        client.post(
            f"/v1/libraries/{library_id}/sources",
            params={"filename": "overtime.md"},
            content=body.encode("utf-8") + "再补充一段。\n".encode(),
            headers={"Content-Type": "application/octet-stream"},
        )
        s1, s2 = shown_chars_of(library, [paths[0]]), shown_chars_of(library, [paths[1]])
        big = paths[0] if s1 > s2 else paths[1]
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(max(s1, s2) - 1))
    model.replies = {"plan": plan_reply(paths)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    detail = report["failure_detail"]
    assert "一份就超过上限" in detail and big in detail and "拆成几份" in detail
    assert "没有哪一份单独超过" not in detail
    assert report["model_calls"] == 4


def test_two_over_limit_articles_get_a_block_each_in_order(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    size = shown_chars_of(library, paths)
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(size - 1))
    plan = json.loads(plan_reply(paths))
    second = dict(plan["articles"][0])
    second["slug"] = "overtime-rules"
    plan["articles"].append(second)
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["failure_reason"] == "compile-plan-invalid"
    detail = report["failure_detail"]
    assert "第 1 篇" in detail and "第 2 篇" in detail
    assert detail.index("articles[0].sources input-too-large：第 1 篇") < detail.index(
        "articles[1].sources input-too-large：第 2 篇"
    )
    assert "。。" not in detail and "。；" not in detail and "。，" not in detail


def test_a_source_missing_from_the_library_is_not_listed_in_the_size_report(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    s1 = shown_chars_of(library, [paths[0]])
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", str(s1 - 1))
    plan = json.loads(plan_reply([paths[0]]))
    plan["articles"][0]["sources"] = [paths[0], "raw/articles/no-such-file.md"]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    codes = [error["code"] for error in report["errors"]]
    assert "source-not-found" in codes and "input-too-large" in codes
    detail = report["failure_detail"]
    assert "no-such-file.md：0 个字符" not in detail
    assert f"- {paths[0]}：" in detail


def test_the_default_limit_of_80000_is_said_in_the_report(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    made = client.post("/v1/libraries", json={"name": "annual"})
    library_id_2 = made.json()["id"]
    big = "".join(f"第{number}行" + "字" * 94 + "\n" for number in range(1, 901))
    answer = client.post(
        f"/v1/libraries/{library_id_2}/sources",
        params={"filename": "annual-report.md"},
        content=big.encode("utf-8"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert answer.status_code == 201
    big_path = answer.json()["path"]
    monkeypatch.delenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", raising=False)
    model.replies = {"plan": plan_reply([big_path])}

    report = generate(client, library_id_2).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    assert "80000" in report["failure_detail"]


def test_plan_fault_lines_without_the_numbers_falls_back_to_one_line():
    from lore_library.files_compile import _plan_fault_lines

    plan = {"articles": [{"slug": SLUG, "title": "考勤制度", "category": "reference", "sources": []}]}
    errors = [{"path": "articles[0].sources", "code": "input-too-large", "detail": f"{SLUG}: 9 characters"}]

    detail = _plan_fault_lines(errors, plan)

    assert detail.splitlines() == [
        "articles[0].sources input-too-large："
        "这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“考勤制度”。"
    ]


@pytest.mark.parametrize(
    "article",
    [
        {"slug": SLUG, "category": "reference", "sources": ["raw/articles/attendance.md"]},
        {"slug": SLUG, "title": 123, "category": "reference", "sources": ["raw/articles/attendance.md"]},
    ],
)
def test_an_over_limit_block_omits_a_missing_or_non_string_title(article):
    from lore_library.files_compile import _plan_fault_lines

    path = "raw/articles/attendance.md"
    plan = {"articles": [article]}
    errors = [{"path": "articles[0].sources", "code": "input-too-large", "detail": f"{SLUG}: 10 characters"}]

    detail = _plan_fault_lines(errors, plan, {path: {"line_count": 1}}, {path: 10}, 5)

    assert f"第 1 篇（{SLUG}）的来源" in detail
    assert "标题“None”" not in detail and "标题“123”" not in detail


@pytest.mark.parametrize(
    "plan,index",
    [
        ({}, 0),
        ({"articles": []}, 0),
        ({"articles": [{"slug": SLUG, "title": "考勤制度", "sources": []}]}, 1),
    ],
)
def test_an_over_limit_block_without_a_matching_article_falls_back_to_one_line(plan, index):
    from lore_library.files_compile import _plan_fault_lines

    path = "raw/articles/attendance.md"
    errors = [
        {
            "path": f"articles[{index}].sources",
            "code": "input-too-large",
            "detail": f"{SLUG}: 10 characters",
        }
    ]

    detail = _plan_fault_lines(errors, plan, {path: {"line_count": 1}}, {path: 10}, 5)

    assert detail == (
        f"articles[{index}].sources input-too-large："
        "这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered。"
    )


def test_the_plan_prompt_tells_how_to_write_a_slug(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    report = generate(client, library_id).json()

    assert report["published"] is True
    prompt = model.prompts["plan"]
    assert "小写字母" in prompt and "连字符" in prompt and "字母开头" in prompt and "60" in prompt
    assert "来源的路径" in prompt and "不写进" in prompt
    assert "不能一样" in prompt
    assert "也不能和上面“库里现有的文章”里的任何一个一样" in prompt


def test_the_plan_prompt_tells_how_long_the_sources_of_one_article_may_be(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", "123456")
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    report = generate(client, library_id).json()

    assert report["published"] is True
    prompt = model.prompts["plan"]
    library = client.app.state.libraries.get(library_id)
    line = [item for item in prompt.splitlines() if item.startswith(f"- {paths[0]}，")][0]
    assert f"{shown_chars_of(library, [paths[0]])} 个字符" in line  # the size the check counts
    assert "一篇文章的 sources 加起来不超过 123456 个字符" in prompt  # and the limit itself
    assert "分给别的文章" in prompt and "分不出去的放进 not_covered" in prompt


def test_a_report_of_a_duplicate_slug_names_both_articles(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"].append(dict(plan["articles"][0]))
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "compile-plan-invalid"
    assert {"path": "articles[1].slug", "code": "duplicate-slug", "detail": SLUG} in report["errors"]
    detail = report["failure_detail"]
    assert "articles[1]" in detail and "duplicate-slug" in detail and "articles[0]" in detail
    line = [item for item in detail.splitlines() if "duplicate-slug" in item][0]
    assert line.index("articles[0]") < line.index("要不一样")  # who is at fault, then the rule
    assert "。。" not in detail and "。；" not in detail and "。，" not in detail
    assert report["model_calls"] == 3


def test_an_invalid_slug_of_a_path_no_longer_hides_its_sources(compiled):
    client, library_id, model, paths = compiled
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["slug"] = paths[0]
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"][0] == {"path": "articles[0].slug", "code": "invalid-slug", "detail": paths[0]}
    assert "uncovered-source-missing" not in [error["code"] for error in report["errors"]]
    detail = report["failure_detail"]
    assert "articles[0]" in detail and "invalid-slug" in detail and "小写字母" in detail


# -- a source that is expired or superseded -----------------------------------------------------


def mark_superseded(library, old, new, until=None):
    """A hand edit of the front matter of a raw file, the fields [L8a-1] #147 will write."""
    head, body = frontmatter.split(library.read_bytes(old).decode("utf-8"))
    fields = frontmatter.load(head)
    fields["lore_status"] = "superseded"
    fields["lore_superseded_by"] = new
    if until:
        fields["lore_valid_until"] = until
    text = "\n".join([frontmatter.DELIMITER, frontmatter.dump(fields), frontmatter.DELIMITER, "", body])
    library.apply({old: text.encode("utf-8")}, "ingest", "a hand edit")


def test_an_article_of_a_superseded_source_says_so_and_recompiles_to_nothing(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    mark_superseded(library, paths[0], paths[1], until="2026-06-30")
    model.replies = {
        "plan": plan_reply([paths[0], paths[1]]),
        f"write:{SLUG}": write_reply([paths[0], paths[1]]),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    fields = frontmatter.load(
        frontmatter.split(library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8"))[0]
    )
    assert fields["lore_stale_sources"] == [paths[0]]
    model.replies = {}

    second = generate(client, library_id).json()

    assert second["status"] == "completed"
    assert second["published"] is False
    assert second["model_calls"] == 0
    assert second["survey"] == {"uncovered": 0, "flagged": 0, "stale": 0}


def test_an_article_of_current_sources_has_no_stale_field(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True

    fields = frontmatter.load(
        frontmatter.split(library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8"))[0]
    )

    assert "lore_stale_sources" not in fields


def test_the_prompt_says_the_validity_and_the_succession_of_a_source(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    mark_superseded(library, paths[0], paths[1], until="2026-06-30")
    model.replies = {
        "plan": plan_reply([paths[0], paths[1]]),
        f"write:{SLUG}": write_reply([paths[0], paths[1]]),
    }
    assert generate(client, library_id).json()["published"] is True

    prompt = model.prompts[f"write:{SLUG}"]

    assert "有效到 2026-06-30（含当天）" in prompt
    assert f"被 {paths[1]} 取代" in prompt


def test_the_prompt_of_plain_sources_says_none_of_it(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"] is True

    prompt = model.prompts[f"write:{SLUG}"]

    assert "有效到" not in prompt
    assert "被 " + paths[0] + " 取代" not in prompt
    assert "，原因：" not in prompt


# -- what the compile sends to the HTTP model --------------------------------------------------


def test_a_write_asks_the_http_model_for_low_effort_and_16384_tokens(monkeypatch, tmp_path):
    with http_compiled(monkeypatch, tmp_path) as (client, library_id, server, paths):
        server.script.extend(
            [*reading_responses(), http_reply(plan_reply(paths)), http_reply(write_reply(paths))]
        )

        report = generate(client, library_id).json()

        assert report["published"] is True
        assert report["model"] == "glm-5.4"
        assert len(server.received) == 4
        plan_body, write_body = (request["body"] for request in server.received[2:])
        assert [
            (body["model"], body.get("reasoning_effort"), body["max_tokens"])
            for body in (plan_body, write_body)
        ] == [("glm-5.4", None, 16000), ("glm-5.4", "low", 16384)]
        calls = client.get(f"/v1/runs/{report['run_id']}").json()["calls"]
        assert [
            (
                call["label"],
                call["request"]["model"],
                call["request"]["reasoning_effort"],
                call["request"]["max_tokens"],
            )
            for call in calls
        ] == [
            ("read-source", "glm-5.4", None, 16000),
            ("read-source", "glm-5.4", None, 16000),
            ("plan", "glm-5.4", None, 16000),
            (f"write:{SLUG}", "glm-5.4", "low", 16384),
        ]


def test_a_write_repair_also_asks_for_low_effort_and_16384_tokens(monkeypatch, tmp_path):
    with http_compiled(monkeypatch, tmp_path) as (client, library_id, server, paths):
        server.script.extend(
            [
                *reading_responses(),
                http_reply(plan_reply(paths)),
                http_reply("不是 JSON 对象"),
                http_reply(write_reply(paths)),
            ]
        )

        report = generate(client, library_id).json()

        assert report["published"] is True
        assert [
            (request["body"].get("reasoning_effort"), request["body"]["max_tokens"])
            for request in server.received[2:]
        ] == [(None, 16000), ("low", 16384), ("low", 16384)]
        calls = client.get(f"/v1/runs/{report['run_id']}").json()["calls"]
        assert [call["label"] for call in calls] == [
            "read-source",
            "read-source",
            "plan",
            f"write:{SLUG}",
            f"write:{SLUG}:repair",
        ]
        assert (calls[4]["request"]["reasoning_effort"], calls[4]["request"]["max_tokens"]) == (
            "low",
            16384,
        )


def test_a_validation_failure_repair_also_asks_for_low_effort_and_16384_tokens(monkeypatch, tmp_path):
    with http_compiled(monkeypatch, tmp_path) as (client, library_id, server, paths):
        server.script.extend(
            [
                *reading_responses(),
                http_reply(plan_reply(paths)),
                http_reply(write_reply(paths, quote_ok=False)),
                http_reply(write_reply(paths)),
            ]
        )

        report = generate(client, library_id).json()

        assert report["status"] == "completed"
        assert report["published"] is True
        assert report["articles"][0]["attempts"] == 2
        _, write_body, repair_body = (request["body"] for request in server.received[2:])
        assert (write_body.get("reasoning_effort"), write_body["max_tokens"]) == ("low", 16384)
        assert (repair_body.get("reasoning_effort"), repair_body["max_tokens"]) == ("low", 16384)
        calls = client.get(f"/v1/runs/{report['run_id']}").json()["calls"]
        assert [call["label"] for call in calls] == [
            "read-source",
            "read-source",
            "plan",
            f"write:{SLUG}",
            f"write:{SLUG}:repair",
        ]
        assert (calls[3]["request"]["reasoning_effort"], calls[3]["request"]["max_tokens"]) == (
            "low",
            16384,
        )
        assert (calls[4]["request"]["reasoning_effort"], calls[4]["request"]["max_tokens"]) == (
            "low",
            16384,
        )


def test_a_configured_32768_output_limit_reaches_the_write_request(monkeypatch, tmp_path):
    with http_compiled(monkeypatch, tmp_path, LORE_LIBRARY_MODEL_OUTPUT_LIMIT="32768") as (
        client,
        library_id,
        server,
        paths,
    ):
        server.script.extend(
            [*reading_responses(), http_reply(plan_reply(paths)), http_reply(write_reply(paths))]
        )

        report = generate(client, library_id).json()

        assert report["published"] is True
        plan_body, write_body = (request["body"] for request in server.received[2:])
        assert (plan_body.get("reasoning_effort"), plan_body["max_tokens"]) == (None, 16000)
        assert (write_body.get("reasoning_effort"), write_body["max_tokens"]) == ("low", 32768)
        calls = client.get(f"/v1/runs/{report['run_id']}").json()["calls"]
        assert calls[3]["request"]["max_tokens"] == 32768
        assert calls[3]["request"]["reasoning_effort"] == "low"


def test_an_incompatible_output_limit_is_reported_when_the_compile_needs_the_model(monkeypatch, tmp_path):
    with service(monkeypatch, tmp_path) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        assert made.status_code == 201
        library_id = made.json()["id"]
        upload_source(client, library_id, "attendance.md", ATTENDANCE)
        monkeypatch.setenv("LORE_LIBRARY_MODEL", "zhipuai-coding-plan/glm-5.4")
        monkeypatch.setenv("LORE_LIBRARY_LLM_BASE_URL", "http://127.0.0.1:9/v1")
        monkeypatch.setenv("LORE_LIBRARY_TOKEN_COMMAND", "/bin/echo not-a-key")
        monkeypatch.setenv("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "40000")

        report = generate(client, library_id).json()

        assert report["status"] == "failed"
        assert report["published"] is False
        assert report["failure_reason"] == "runtime-unavailable"
        assert report["failure_detail"] == (
            "LORE_LIBRARY_MODEL_OUTPUT_LIMIT must be an integer from 1 to 32768"
        )


@pytest.mark.parametrize(
    "reply, detail",
    [
        (
            http_reply("", "stop", reasoning="很长的思考" * 100),
            "content is empty",
        ),
        (http_reply('{"title": "考点', "length"), "finish_reason is 'length'"),
    ],
    ids=["thinking-used-all-and-content-empty", "output-truncated"],
)
def test_a_failed_write_keeps_the_old_article_and_publishes_nothing(monkeypatch, tmp_path, reply, detail):
    with http_compiled(monkeypatch, tmp_path) as (client, library_id, server, paths):
        server.script.extend(
            [*reading_responses(), http_reply(plan_reply(paths)), http_reply(write_reply(paths))]
        )
        assert generate(client, library_id).json()["published"] is True
        library = client.app.state.libraries.get(library_id)
        old_path = f"wiki/references/{SLUG}.md"
        old_text = library.read_bytes(old_path)
        leave = upload_source(client, library_id, "leave.md", "请假要提前一天申请。\n")
        revision = client.get(f"/v1/libraries/{library_id}").json()["revision"]
        plan = {
            "articles": [
                {
                    "slug": "leave-policy",
                    "action": "create",
                    "title": "请假规定",
                    "category": "reference",
                    "sources": [leave],
                    "reason": "新来源",
                }
            ],
            "drop": [],
            "not_covered": [],
        }
        server.script.extend(
            [
                http_reply(reading_reply("L1|请假要提前一天申请。")),
                http_reply(json.dumps(plan, ensure_ascii=False)),
                reply,
            ]
        )

        report = generate(client, library_id).json()

        assert report["status"] == "failed"
        assert report["published"] is False
        assert report["failure_reason"] == "runtime-failed"
        assert report["failure_detail"] == detail
        assert report["model_calls"] == 3
        assert library.read_bytes(old_path) == old_text
        assert not (library.path / "wiki/references/leave-policy.md").exists()
        assert client.get(f"/v1/libraries/{library_id}").json()["revision"] == revision


# -- a call to the model that fails -------------------------------------------------------------


@pytest.mark.parametrize("reported", [True, False])
def test_failed_write_usage_is_included_or_left_unknown(monkeypatch, tmp_path, reported):
    def reply(text, finish, usage):
        return say(
            {
                "choices": [{"message": {"content": text}, "finish_reason": finish}],
                "usage": usage,
            }
        )

    with http_compiled(monkeypatch, tmp_path) as (client, library_id, server, paths):
        server.script.extend(
            [
                *[
                    reply(text, "stop", {"prompt_tokens": 10, "completion_tokens": 5})
                    for text in reading_texts()
                ],
                reply(plan_reply(paths), "stop", {"prompt_tokens": 10, "completion_tokens": 5}),
                reply(
                    "partial", "length", {"prompt_tokens": 17, "completion_tokens": 23} if reported else None
                ),
            ]
        )
        report = generate(client, library_id).json()
        assert report["failure_reason"] == "runtime-failed"
        assert report["model_calls"] == 4
        assert report["usage"]["input_tokens"] == (47 if reported else None)
        assert report["usage"]["output_tokens"] == (38 if reported else None)
        assert report["usage"]["cached_tokens"] is None
        run = client.get(f"/v1/runs/{report['run_id']}").json()
        assert run["usage"] == report["usage"]
        assert [row["outcome"] for row in run["calls"]] == ["ok", "ok", "ok", "failed"]


@pytest.mark.parametrize("code", ["runtime-rejected", "runtime-failed", "runtime-unavailable"])
def test_a_failing_model_fails_the_compile_without_publishing(monkeypatch, tmp_path, code):
    failing = ErroringModel(code)
    with service(monkeypatch, tmp_path, model=failing) as own:
        made = own.post("/v1/libraries", json={"name": "once"})
        assert made.status_code == 201
        own_id = made.json()["id"]
        own.post(
            f"/v1/libraries/{own_id}/sources",
            params={"filename": "attendance.md"},
            content=ATTENDANCE.encode("utf-8"),
            headers={"Content-Type": "application/octet-stream"},
        )
        revision = own.get(f"/v1/libraries/{own_id}").json()["revision"]

        answer = own.post(f"/v1/libraries/{own_id}/wiki/generate", json={})

        assert answer.status_code == 200
        report = answer.json()
        assert report["status"] == "failed"
        assert report["published"] is False
        assert report["failure_reason"] == code
        assert report["failure_detail"] == "the provider said no"
        assert report["model_calls"] == 1
        assert report["revision"] is not None and report["commit"] is not None
        run = json.loads(
            (own.app.state.settings.runtime_dir / "runs" / f"compile-{report['run_id']}.json").read_text(
                encoding="utf-8"
            )
        )
        assert len(run["calls"]) == report["model_calls"]  # the failed call is recorded all the same
        assert run["calls"][0]["outcome"] == "failed"
        assert own.app.state.libraries.get(own_id).revision() == revision


def test_a_model_that_answers_with_another_name_is_said_in_the_notes(compiled):
    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    def record_with_the_wrong_name(request):
        model.labels.append(request.label)
        return ModelResponse(
            text=reading_reply(request.prompt)
            if request.label == "read-source"
            else model.replies[request.label],
            usage=None,
            record={
                "label": request.label,
                "outcome": "ok",
                "request": {"model": "glm-5.4"},
                "response": {"model": "glm-other"},
            },
        )

    model.complete = record_with_the_wrong_name

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    mismatches = [note for note in report["notes"] if note["code"] == "model-mismatch"]
    assert len(mismatches) == 4
    assert mismatches[0]["detail"] == "asked glm-5.4, the provider answered glm-other"


# -- the links to a dropped article are cleaned in the release ----------------------------------


def test_a_dropped_article_has_its_links_taken_out_in_the_release(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    plan = two_article_plan(paths)
    attendance = json.loads(one_article_reply(paths[0], "全职员工每个工作日工作八小时。"))
    attendance["title"] = "考勤制度"
    attendance["summary"] = "工作时间。"
    attendance["body"] = "全职员工每个工作日工作八小时。[^k1]\n"
    attendance["see_also"] = [{"slug": "overtime-rules", "note": "加班", "back_note": "考勤的规定"}]
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": json.dumps(attendance, ensure_ascii=False),
        "write:overtime-rules": one_article_reply(paths[1], "加班需要部门负责人批准。"),
    }
    assert generate(client, library_id).json()["published"] is True
    other = "wiki/references/overtime-rules.md"
    assert "## See Also" in library.read_bytes(other).decode("utf-8")

    drop = {
        "articles": [],
        "drop": [{"slug": "overtime-rules", "reason": "来源没有了"}],
        "not_covered": [],
    }
    other_text = library.read_bytes(other).decode("utf-8")
    library.apply(
        {other: frontmatter.replace(other_text, {"lore_needs_recompile": "true"}).encode("utf-8")},
        "ingest",
        "a hand edit",
    )
    model.replies = {"plan": json.dumps(drop, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert [item["slug"] for item in report["dropped"]] == ["overtime-rules"]
    kept = library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")
    assert "[[overtime-rules" not in kept
    assert "## See Also" not in kept  # the only line went, and the title with it
    assert "考勤的规定" not in kept  # neither the back note of the line that went
    fields = frontmatter.load(frontmatter.split(kept)[0])
    assert fields["sources"] == [paths[0]]  # nothing of the dropped article is left in the header
    assert not (library.path / other).exists()  # the dropped article is gone


# -- LL-187 #187: the compile answers 200 and a report whatever the error ------------------------


def library_of(client, library_id):
    return client.app.state.libraries.get(library_id)


def test_generate_answers_failed_internal_error_when_schema_md_is_missing(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    (library.path / "schema.md").rename(library.path / "schema.md.bak")

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "internal-error"
    assert "schema.md" in report["failure_detail"]
    assert report["run_id"]
    assert client.get(f"/v1/runs/{report['run_id']}").status_code == 200


def test_generate_answers_failed_internal_error_when_a_non_model_error_escapes(compiled, monkeypatch):
    import lore_library.library_disk as library_disk

    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    real_sync = library_disk.DiskLibrary.sync
    calls = []

    def flaky(self):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("sync exploded")
        return real_sync(self)

    monkeypatch.setattr(library_disk.DiskLibrary, "sync", flaky)

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "internal-error"
    assert "RuntimeError" in report["failure_detail"]
    assert report["run_id"]


def test_generate_says_in_chinese_what_broke_when_schema_md_is_missing(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    (library.path / "schema.md").rename(library.path / "schema.md.bak")

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "internal-error"
    detail = report["failure_detail"]
    assert detail[0] >= "\u4e00"
    assert "schema.md" in detail
    assert "文件" in detail
    assert "FileNotFoundError" in detail


def test_generate_names_the_file_that_is_not_utf8_and_the_encoding_problem(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    (library.path / "schema.md").write_bytes(b"\xff\xfe not utf-8\n")

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "internal-error"
    detail = report["failure_detail"]
    assert detail[0] >= "\u4e00"
    assert "不是 UTF-8 文本" in detail
    assert str(library.path) not in detail
    assert "schema.md" in detail
    assert "UnicodeDecodeError" in detail
    assert "can't decode" in detail


def test_the_library_object_exposes_the_wiki_id_it_was_opened_for(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)

    assert library.wiki_id == library_id
    with pytest.raises(AttributeError):
        library.wiki_id = "another"


def test_the_compile_falls_back_to_the_public_wiki_id_and_leaves_an_unknown_one_empty():
    from lore_library.files_compile import _wiki_id_of
    from lore_library.library_git import LibraryError

    class UnreadableConfig:
        wiki_id = "the-opened-library"

        def config(self):
            raise LibraryError("not-a-library", "config.md cannot be read")

    assert _wiki_id_of(UnreadableConfig()) == "the-opened-library"
    assert _wiki_id_of(UnreadableConfig(), fallback="from-the-path") == "from-the-path"

    class NeverOpened(UnreadableConfig):
        wiki_id = None

    assert _wiki_id_of(NeverOpened()) == ""  # not the string "None"


def test_generate_says_in_chinese_when_git_sync_fails(compiled, monkeypatch):
    import lore_library.library_disk as library_disk
    from lore_library.library_git import LibraryError

    client, library_id, model, paths = compiled

    def broken_sync(self):
        raise LibraryError(
            "git-failed", "git status: fatal: Unable to create '…/.git/index.lock': File exists."
        )

    monkeypatch.setattr(library_disk.DiskLibrary, "sync", broken_sync)

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "internal-error"
    assert "Git" in report["failure_detail"]
    assert "index.lock" in report["failure_detail"]


def test_generate_says_in_chinese_when_the_library_directory_cannot_be_written(compiled, monkeypatch):
    import lore_library.library_disk as library_disk
    from lore_library.library_git import LibraryError

    client, library_id, model, paths = compiled

    def broken_sync(self):
        raise LibraryError("io-failure", "No space left on device")

    monkeypatch.setattr(library_disk.DiskLibrary, "sync", broken_sync)

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "internal-error"
    assert "磁盘" in report["failure_detail"]


def test_generate_answers_a_report_when_config_md_is_missing_after_the_open(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    (library.path / "config.md").rename(library.path / "config.md.bak")

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "internal-error"
    assert "config.md" in report["failure_detail"]
    assert report["library_id"] == library_id
    assert report["run_id"]
    assert client.get(f"/v1/runs/{report['run_id']}").status_code == 200


def test_generate_answers_a_report_when_config_md_names_no_library(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    (library.path / "config.md").write_text(
        "---\nwiki_id: 'not a wiki id!'\n---\n\n# attendance\n\nA library of one.\n",
        encoding="utf-8",
    )

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] == "failed"
    assert report["failure_reason"] == "internal-error"
    assert "config.md" in report["failure_detail"]
    assert report["library_id"] == library_id


def test_generate_answers_commit_outcome_unknown_when_the_commit_outcome_is_not_known(compiled, monkeypatch):
    import lore_library.library_disk as library_disk
    from lore_library.library_git import LibraryError

    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    def broken_apply(self, changes, operation, summary):
        raise LibraryError("commit-outcome-unknown", "git commit: the outcome cannot be recovered")

    monkeypatch.setattr(library_disk.DiskLibrary, "apply", broken_apply)

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "commit-outcome-unknown"
    assert "重新打开" in report["failure_detail"]


def test_generate_answers_library_changed_with_a_sentence_when_the_work_tree_is_dirty(compiled, monkeypatch):
    import lore_library.library_disk as library_disk
    from lore_library.library_git import LibraryError

    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    def broken_apply(self, changes, operation, summary):
        raise LibraryError("dirty-tree", "the work tree has uncommitted changes: sync first")

    monkeypatch.setattr(library_disk.DiskLibrary, "apply", broken_apply)

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "library-changed"
    assert report["failure_detail"] is not None
    assert "没提交的改动" in report["failure_detail"]


def test_generate_answers_internal_error_when_the_release_fails_on_the_disk(compiled, monkeypatch):
    import lore_library.library_disk as library_disk
    from lore_library.library_git import LibraryError

    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    def broken_apply(self, changes, operation, summary):
        raise LibraryError("io-failure", "No space left on device")

    monkeypatch.setattr(library_disk.DiskLibrary, "apply", broken_apply)

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "internal-error"
    assert "磁盘" in report["failure_detail"]


def test_generate_answers_the_report_when_the_processing_record_cannot_be_written(compiled, monkeypatch):
    import lore_library.runs as runs

    client, library_id, model, paths = compiled
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    def broken_finish(self, fields):
        raise OSError("No space left on device")

    monkeypatch.setattr(runs.Run, "finish", broken_finish)

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] != "failed"
    assert report["run_id"] is None
    assert [note["code"] for note in report["notes"]] == ["run-record-failed"]


def test_compile_skips_the_unparsable_article_and_rebuilds_the_relations(compiled):
    from test_relations import RELATION, compile_one, rows_of

    client, library_id, model, paths = compiled
    compile_one(client, library_id, model, paths, [RELATION])
    made = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": "leave.md"},
        content="请假要提前一天申请。\n".encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert made.status_code == 201
    new_path = made.json()["path"]
    model.replies = {
        "plan": json.dumps(
            {
                "articles": [
                    {
                        "slug": "leave-policy",
                        "action": "create",
                        "title": "请假规定",
                        "category": "reference",
                        "sources": [new_path],
                        "reason": "新来源",
                    }
                ],
                "drop": [],
                "not_covered": [],
            },
            ensure_ascii=False,
        ),
        "write:leave-policy": one_article_reply(new_path, "请假要提前一天申请。"),
    }
    assert generate(client, library_id).json()["published"] is True

    # the hand edit: a plain footnote that parse_article refuses
    library = library_of(client, library_id)
    bad_path = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(bad_path).decode("utf-8")
    library.apply({bad_path: (text + "\n手改的脚注[^1]\n").encode("utf-8")}, "ingest", "a hand edit")

    model.replies = {
        "plan": json.dumps(
            {
                "articles": [
                    {
                        "slug": "leave-policy",
                        "action": "update",
                        "title": "请假规定",
                        "category": "reference",
                        "sources": [new_path],
                        "reason": "再看一遍",
                    }
                ],
                "drop": [],
                # the hand-broken article no longer counts as covering its sources
                "not_covered": [
                    {"path": paths[0], "reason": "没有文章了"},
                    {"path": paths[1], "reason": "没有文章了"},
                ],
            },
            ensure_ascii=False,
        ),
        "write:leave-policy": one_article_reply(new_path, "请假要提前一天申请。"),
    }
    report = generate(client, library_id).json()

    assert report["status"] == "completed", report
    assert report["published"] is True
    assert any(
        note["code"] == "relations-skipped" and bad_path in note["detail"] for note in report["notes"]
    ), report["notes"]
    rows = rows_of(library)
    assert all(row.get("article") != bad_path for row in rows)
    assert any(row.get("article") == "wiki/references/leave-policy.md" for row in rows)


# -- #355: compile publish protects hand edits and refuses false drops -------------------------


def compile_single_article(client, library_id, model, paths):
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    report = generate(client, library_id).json()
    assert report["status"] == "completed" and report["published"] is True
    return library_of(client, library_id)


def compile_linked_pair(client, library_id, model, paths):
    """Two articles, the first one naming the second in See Also, so the release also writes a
    backlink into the second."""
    model.replies = {
        "plan": json.dumps(two_article_plan(paths), ensure_ascii=False),
        f"write:{SLUG}": write_reply(
            paths[:1], see_also=[{"slug": "overtime-rules", "note": "加班", "back_note": "考勤的规定"}]
        ),
        "write:overtime-rules": one_article_reply(paths[1], "加班需要部门负责人批准。"),
    }
    report = generate(client, library_id).json()
    assert report["status"] == "completed" and report["published"] is True
    return library_of(client, library_id)


def flag_article(library, path):
    text = library.read_bytes(path).decode("utf-8")
    library.apply(
        {path: frontmatter.replace(text, {"lore_needs_recompile": "true"}).encode("utf-8")},
        "ingest",
        "a hand edit",
    )
    return library.read_bytes(path).decode("utf-8")


def commit_subjects(library, since):
    return library.git.run("log", "--format=%s", f"{since}..HEAD").splitlines()


def changed_paths(library, before, after):
    return set(library.git.run("diff", "--name-only", f"{before}..{after}").splitlines())


def test_a_plain_update_publishes_and_rebuilds_relations(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    article = f"wiki/references/{SLUG}.md"
    flag_article(library, article)
    before_revision = library.revision()
    before_commit = library.git.head()
    plan = {
        "articles": [
            {
                "slug": SLUG,
                "action": "update",
                "title": "考勤制度",
                "category": "reference",
                "sources": [paths[0]],
                "reason": "来源减少，重写这一篇",
            }
        ],
        "drop": [],
        "not_covered": [],
    }
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(paths[:1]),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["skipped"] == [] and report["dropped"] == []
    assert report["revision"] == before_revision + 1
    assert report["commit"] == library.git.head() != before_commit
    assert [(item["slug"], item["action"]) for item in report["articles"]] == [(SLUG, "update")]
    fields = frontmatter.load(frontmatter.split(library.read_bytes(article).decode("utf-8"))[0])
    assert fields["sources"] == [paths[0]]
    assert "lore_needs_recompile" not in fields
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").splitlines()
        if line
    ]
    assert any(
        row["kind"] == "article-cites-source" and row["article"] == article and row["path"] == paths[0]
        for row in rows
    )
    assert all(row.get("path") != paths[1] for row in rows)
    diff = changed_paths(library, before_commit, report["commit"])
    assert {article, "lore/relations.jsonl", "log.md"} <= diff
    assert not any(path.startswith("raw/") for path in diff)


def test_a_plain_delete_publishes_the_removal_and_cleans_the_links(compiled):
    client, library_id, model, paths = compiled
    library = compile_linked_pair(client, library_id, model, paths)
    kept = f"wiki/references/{SLUG}.md"
    dropped = "wiki/references/overtime-rules.md"
    assert "[[overtime-rules" in library.read_bytes(kept).decode("utf-8")
    flag_article(library, dropped)
    before_revision = library.revision()
    before_commit = library.git.head()
    plan = {
        "articles": [],
        "drop": [{"slug": "overtime-rules", "reason": "来源没有了"}],
        "not_covered": [],
    }
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["articles"] == []
    assert report["skipped"] == []
    assert report["dropped"] == [{"slug": "overtime-rules", "path": dropped, "reason": "来源没有了"}]
    assert report["revision"] == before_revision + 1
    assert report["commit"] == library.git.head() != before_commit
    assert not (library.path / dropped).exists()
    text = library.read_bytes(kept).decode("utf-8")
    assert "[[overtime-rules" not in text
    assert "## See Also" not in text
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").splitlines()
        if line
    ]
    assert all(row.get("article") != dropped for row in rows)
    assert all(row.get("path") != paths[1] for row in rows)
    diff = changed_paths(library, before_commit, report["commit"])
    assert {kept, dropped, "lore/relations.jsonl", "log.md"} <= diff
    assert not any(path.startswith("raw/") for path in diff)


def test_a_plain_delete_is_not_an_empty_commit(compiled):
    client, library_id, model, paths = compiled
    library = compile_linked_pair(client, library_id, model, paths)
    dropped = "wiki/references/overtime-rules.md"
    flag_article(library, dropped)
    before_commit = library.git.head()
    model.replies = {
        "plan": json.dumps(
            {
                "articles": [],
                "drop": [{"slug": "overtime-rules", "reason": "来源没有了"}],
                "not_covered": [],
            },
            ensure_ascii=False,
        )
    }

    report = generate(client, library_id).json()

    assert report["published"] is True
    subjects = commit_subjects(library, before_commit)
    assert len(subjects) == 1 and subjects[0].startswith("compile:")
    assert report["commit"] == library.git.head()


def test_a_drop_changed_during_the_compile_keeps_the_article_and_is_skipped(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    article = f"wiki/references/{SLUG}.md"
    flag_article(library, article)
    before_revision = library.revision()
    before_commit = library.git.head()
    edited = library.read_bytes(article).decode("utf-8") + "\n用户手改的一段。\n"
    model.hand = {"plan": lambda: overwrite(library, article, edited)}
    model.replies = {
        "plan": json.dumps(
            {
                "articles": [],
                "drop": [{"slug": SLUG, "reason": "来源没有了"}],
                "not_covered": [],
            },
            ensure_ascii=False,
        )
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["failure_reason"] == "none-accepted"
    assert report["published"] is False
    assert report["dropped"] == []
    assert report["articles"] == []
    assert report["skipped"] == [{"slug": SLUG, "code": "changed-during-compile", "path": article}]
    assert library.read_bytes(article) == edited.encode("utf-8")
    assert [
        subject for subject in commit_subjects(library, before_commit) if subject.startswith("compile:")
    ] == []
    assert library.revision() == before_revision + 1  # only the sync committing the hand edit


def compile_pair(client, library_id, model, paths):
    model.replies = {
        "plan": json.dumps(two_article_plan(paths), ensure_ascii=False),
        f"write:{SLUG}": write_reply(paths[:1]),
        "write:overtime-rules": one_article_reply(paths[1], "加班需要部门负责人批准。"),
    }
    report = generate(client, library_id).json()
    assert report["status"] == "completed" and report["published"] is True
    return library_of(client, library_id)


def test_a_backlink_target_changed_during_the_compile_is_skipped_and_not_touched(compiled):
    client, library_id, model, paths = compiled
    library = compile_pair(client, library_id, model, paths)
    origin = f"wiki/references/{SLUG}.md"
    target = "wiki/references/overtime-rules.md"
    flag_article(library, origin)
    edited = library.read_bytes(target).decode("utf-8") + "\n用户手改的一段。\n"
    model.hand = {f"write:{SLUG}": lambda: overwrite(library, target, edited)}
    plan = {
        "articles": [
            {
                "slug": SLUG,
                "action": "update",
                "title": "考勤制度",
                "category": "reference",
                "sources": [paths[0]],
                "reason": "重写这一篇",
            }
        ],
        "drop": [],
        "not_covered": [],
    }
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(
            paths[:1], see_also=[{"slug": "overtime-rules", "note": "加班", "back_note": "考勤的规定"}]
        ),
    }

    report = generate(client, library_id).json()

    assert report["status"] == "partial"
    assert report["published"] is True
    assert report["skipped"] == [{"slug": "overtime-rules", "code": "changed-during-compile", "path": target}]
    assert [(item["slug"], item["action"]) for item in report["articles"]] == [(SLUG, "update")]
    assert report["dropped"] == []
    assert library.read_bytes(target) == edited.encode("utf-8")  # no backlink line was added
    assert "[[attendance-policy" not in edited
    latest = library.git.head()
    assert latest == report["commit"]
    diff = changed_paths(library, latest + "~1", latest)
    assert target not in diff
    assert origin in diff and "lore/relations.jsonl" in diff


def test_an_article_with_a_link_to_a_dropped_one_changed_during_the_compile_is_skipped(compiled):
    client, library_id, model, paths = compiled
    library = compile_linked_pair(client, library_id, model, paths)
    kept = f"wiki/references/{SLUG}.md"
    dropped = "wiki/references/overtime-rules.md"
    flag_article(library, dropped)
    edited = library.read_bytes(kept).decode("utf-8") + "\n用户手改的一段。\n"
    model.hand = {"plan": lambda: overwrite(library, kept, edited)}
    model.replies = {
        "plan": json.dumps(
            {
                "articles": [],
                "drop": [{"slug": "overtime-rules", "reason": "来源没有了"}],
                "not_covered": [],
            },
            ensure_ascii=False,
        )
    }

    report = generate(client, library_id).json()

    assert report["status"] == "partial"
    assert report["published"] is True
    assert report["skipped"] == [{"slug": SLUG, "code": "changed-during-compile", "path": kept}]
    assert report["dropped"] == [{"slug": "overtime-rules", "path": dropped, "reason": "来源没有了"}]
    assert not (library.path / dropped).exists()
    assert library.read_bytes(kept) == edited.encode("utf-8")
    assert "[[overtime-rules" in edited  # the user's link was not cleaned out by the compile


def test_a_drop_of_an_article_that_is_not_there_is_refused(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    article = f"wiki/references/{SLUG}.md"
    flag_article(library, article)
    before_revision, before_commit = library.revision(), library.git.head()
    plan = {
        "articles": [
            {
                "slug": SLUG,
                "action": "update",
                "title": "考勤制度",
                "category": "reference",
                "sources": paths,
                "reason": "重写这一篇",
            }
        ],
        "drop": [{"slug": "no-such-article", "reason": "来源没有了"}],
        "not_covered": [],
    }
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(paths),
    }
    model.labels.clear()

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"] == [
        {"path": "drop[0].slug", "code": "drop-not-found", "detail": "no-such-article"}
    ]
    assert model.labels == ["plan"]
    assert library.revision() == before_revision and library.git.head() == before_commit


def test_a_drop_of_the_same_article_twice_is_refused(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    article = f"wiki/references/{SLUG}.md"
    original = flag_article(library, article)
    before_revision, before_commit = library.revision(), library.git.head()
    plan = {
        "articles": [],
        "drop": [
            {"slug": SLUG, "reason": "来源没有了"},
            {"slug": SLUG, "reason": "又说了一遍"},
        ],
        "not_covered": [],
    }
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"] == [{"path": "drop[1].slug", "code": "duplicate-drop", "detail": SLUG}]
    assert library.read_bytes(article) == original.encode("utf-8")
    assert library.revision() == before_revision and library.git.head() == before_commit


def test_an_article_updated_and_dropped_in_one_plan_is_refused(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    article = f"wiki/references/{SLUG}.md"
    original = flag_article(library, article)
    before_revision, before_commit = library.revision(), library.git.head()
    plan = {
        "articles": [
            {
                "slug": SLUG,
                "action": "update",
                "title": "考勤制度",
                "category": "reference",
                "sources": paths,
                "reason": "重写这一篇",
            }
        ],
        "drop": [{"slug": SLUG, "reason": "来源没有了"}],
        "not_covered": [],
    }
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(paths),
    }
    model.labels.clear()

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"] == [{"path": "drop[0].slug", "code": "drop-and-update", "detail": SLUG}]
    assert model.labels == ["plan"]
    assert library.read_bytes(article) == original.encode("utf-8")
    assert library.revision() == before_revision and library.git.head() == before_commit


def test_an_empty_plan_publishes_nothing_and_makes_no_commit(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    before_revision, before_commit = library.revision(), library.git.head()
    plan = {
        "articles": [],
        "drop": [],
        "not_covered": [{"path": path, "reason": "先不覆盖"} for path in paths],
    }
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["articles"] == [] and report["dropped"] == []
    assert report["failure_reason"] == "none-accepted"
    assert library.revision() == before_revision and library.git.head() == before_commit


def test_an_empty_plan_with_a_drop_that_matches_nothing_makes_no_commit(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    before_revision, before_commit = library.revision(), library.git.head()
    plan = {
        "articles": [],
        "drop": [{"slug": "no-such-article", "reason": "来源没有了"}],
        "not_covered": [{"path": path, "reason": "先不覆盖"} for path in paths],
    }
    model.replies = {"plan": json.dumps(plan, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"] == [
        {"path": "drop[0].slug", "code": "drop-not-found", "detail": "no-such-article"}
    ]
    assert library.revision() == before_revision and library.git.head() == before_commit


# -- #356: invalid citations of a write are reported, never silently dropped -----------------


def relation_reply(paths, evidence):
    return {
        "subject": "考勤制度",
        "subject_type": "policy",
        "verb": "applies-to",
        "object": "全职员工",
        "object_type": "employee",
        "evidence": evidence,
    }


def test_an_unused_invalid_citation_is_dropped_with_its_key_and_the_valid_ones_publish(compiled):
    client, library_id, model, paths = compiled
    reply = json.loads(write_reply(paths))
    reply["citations"].append(
        {
            "key": "k18b",
            "path": paths[0],
            "start_line": 1,
            "end_line": 1,
            "quote": "全职员工每个工作日工作八小时。",
        }
    )
    reply["relations"] = [relation_reply(paths, ["k1"])]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["articles"] == [
        {
            "slug": SLUG,
            "action": "create",
            "path": f"wiki/references/{SLUG}.md",
            "attempts": 1,
            "citations": 2,
            "relations": 1,
        }
    ]
    assert model.labels == [
        "read-source",
        "read-source",
        "plan",
        f"write:{SLUG}",
    ]  # a spare bad entry is no reason for a repair
    assert [note for note in report["notes"] if note.get("code") == "citation-dropped"] == [
        {
            "code": "citation-dropped",
            "key": "k18b",
            "detail": "k18b: the key of a footnote is k followed by digits, not 'k18b'",
            "slug": SLUG,
        }
    ]
    library = library_of(client, library_id)
    article = library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")
    assert "[^k1]" in article and "[^k2]" in article
    assert "k18b" not in article
    fields = frontmatter.load(frontmatter.split(article)[0])
    assert fields["sources"] == paths
    assert fields["lore_relations"][0]["evidence"] == "k1"
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").splitlines()
        if line
    ]
    assert [row["kind"] for row in rows] == [
        "article-cites-source",
        "article-cites-source",
        "concept-relation",
    ]
    assert rows[2]["evidence"][0]["key"] == "k1"
    assert "k18b" not in library.read_bytes("lore/relations.jsonl").decode("utf-8")


def test_an_unused_citation_with_a_bad_path_is_dropped_with_a_note(compiled):
    client, library_id, model, paths = compiled
    reply = json.loads(write_reply(paths))
    reply["citations"].append(
        {
            "key": "k3",
            "path": "../../concepts/overtime-rules.md",
            "start_line": 1,
            "end_line": 1,
            "quote": "全职员工每个工作日工作八小时。",
        }
    )
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply, ensure_ascii=False)}

    report = generate(client, library_id).json()

    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["articles"][0]["attempts"] == 1
    dropped = [note for note in report["notes"] if note.get("code") == "citation-dropped"]
    assert len(dropped) == 1
    assert dropped[0]["key"] == "k3"
    assert "does not name a file below raw/" in dropped[0]["detail"]
    library = library_of(client, library_id)
    assert "k3" not in library.read_bytes(f"wiki/references/{SLUG}.md").decode("utf-8")


def test_a_used_invalid_key_that_never_repairs_keeps_the_article_out(compiled):
    client, library_id, model, paths = compiled
    bad = json.loads(write_reply(paths))
    bad["citations"][0]["key"] = "k18b"
    bad["body"] = bad["body"].replace("[^k1]", "[^k18b]")
    reply = json.dumps(bad, ensure_ascii=False)
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply,
        f"write:{SLUG}:repair": reply,
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "none-accepted"
    assert model.labels == ["read-source", "read-source", "plan", f"write:{SLUG}", f"write:{SLUG}:repair"]
    refused = report["not_accepted"][0]
    assert refused["attempts"] == 2
    assert refused["errors"][0] == {
        "key": "k18b",
        "code": "invalid_output",
        "detail": "the key of a footnote is k followed by digits, not 'k18b'",
    }
    assert not any(note.get("code") == "citation-dropped" for note in report["notes"])
    library = library_of(client, library_id)
    assert not (library.path / f"wiki/references/{SLUG}.md").exists()


def test_a_body_footnote_key_of_another_form_is_located_without_a_citation_entry(compiled):
    client, library_id, model, paths = compiled
    bad = json.loads(write_reply(paths))
    bad["body"] = bad["body"].replace("[^k1]", "[^k18b]")
    reply = json.dumps(bad, ensure_ascii=False)
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply,
        f"write:{SLUG}:repair": reply,
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    errors = report["not_accepted"][0]["errors"]
    assert {
        "key": "k18b",
        "code": "invalid_output",
        "detail": "the key of a footnote is k followed by digits, not 'k18b'",
    } in errors


def test_a_relation_that_names_an_invalid_citation_key_is_not_pruned(compiled):
    client, library_id, model, paths = compiled
    reply = json.loads(write_reply(paths))
    reply["citations"].append(
        {
            "key": "k18b",
            "path": paths[0],
            "start_line": 1,
            "end_line": 1,
            "quote": "全职员工每个工作日工作八小时。",
        }
    )
    reply["relations"] = [relation_reply(paths, ["k18b"])]
    response = json.dumps(reply, ensure_ascii=False)
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": response,
        f"write:{SLUG}:repair": response,
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert not any(note.get("code") == "citation-dropped" for note in report["notes"])
    errors = report["not_accepted"][0]["errors"]
    assert {
        "key": "k18b",
        "code": "invalid_output",
        "detail": "the key of a footnote is k followed by digits, not 'k18b'",
    } in errors
    assert any(error["key"] == "k18b" and error["code"] == "relation-invalid" for error in errors)
    library = library_of(client, library_id)
    assert not (library.path / f"wiki/references/{SLUG}.md").exists()


@pytest.mark.parametrize(
    ("path", "code", "detail"),
    [
        (
            "../../concepts/overtime-rules.md",
            "invalid_output",
            "does not name a file below raw/ of this library",
        ),
        ("raw/articles/nowhere.md", "source_not_found", "the raw file does not exist in this library"),
    ],
)
def test_a_used_citation_with_a_wrong_path_that_never_repairs_keeps_the_article_out(
    compiled, path, code, detail
):
    client, library_id, model, paths = compiled
    bad = json.loads(write_reply(paths))
    bad["citations"][0]["path"] = path
    reply = json.dumps(bad, ensure_ascii=False)
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": reply,
        f"write:{SLUG}:repair": reply,
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "none-accepted"
    error = next(error for error in report["not_accepted"][0]["errors"] if error["key"] == "k1")
    assert error["code"] == code
    assert detail in error["detail"]
    library = library_of(client, library_id)
    assert not (library.path / f"wiki/references/{SLUG}.md").exists()


def test_repeated_source_text_is_not_guessed_to_another_line(compiled):
    client, library_id, model, paths = compiled
    repeated = upload_source(
        client, library_id, "repeated.md", "重复的一句规定。\n中间的一行。\n重复的一句规定。\n"
    )
    plan = json.loads(plan_reply([repeated]))
    plan["not_covered"] = [
        {"path": paths[0], "reason": "先不覆盖"},
        {"path": paths[1], "reason": "先不覆盖"},
    ]
    bad = json.loads(
        one_article_reply(
            repeated,
            "重复的一句规定。",
            body="重复的一句规定。[^k1]\n",
            start_line=2,
            end_line=2,
        )
    )
    reply = json.dumps(bad, ensure_ascii=False)
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": reply,
        f"write:{SLUG}:repair": reply,
    }

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    errors = report["not_accepted"][0]["errors"]
    assert any(error["key"] == "k1" and error["code"] == "quote_not_found" for error in errors)
    assert "实际在来源正文的 L1" in model.prompts[f"write:{SLUG}:repair"]
    library = library_of(client, library_id)
    assert not (library.path / f"wiki/references/{SLUG}.md").exists()


# -- #198: compile failures keep the original reason and report an empty plan -------------------


def test_model_unconfigured_and_a_record_that_cannot_be_written_still_answers(tmp_path, monkeypatch):
    """The model is not configured and the record cannot be written: the caller still gets the
    report of the configuration failure and the note of the lost record, no 500, no publish and
    no record on disk."""
    import lore_library.runs as runs
    from lore_library.knowledge.llm import UNAVAILABLE, HttpModel

    def unconfigured(env=None):
        raise ModelError(UNAVAILABLE, "LORE_LIBRARY_MODEL must name an llm/model")

    def broken_finish(self, fields):
        raise OSError("No space left on device")

    monkeypatch.setattr(HttpModel, "from_env", unconfigured)
    monkeypatch.setattr(runs.Run, "finish", broken_finish)
    with service(monkeypatch, tmp_path) as client:
        made = client.post("/v1/libraries", json={"name": "attendance"})
        assert made.status_code == 201
        library_id = made.json()["id"]
        uploaded = client.post(
            f"/v1/libraries/{library_id}/sources",
            params={"filename": "attendance.md"},
            content=ATTENDANCE.encode("utf-8"),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert uploaded.status_code == 201
        revision = client.get(f"/v1/libraries/{library_id}").json()["revision"]

        answer = client.post(f"/v1/libraries/{library_id}/wiki/generate", json={})

        assert answer.status_code == 200
        report = answer.json()
        assert report["status"] == "failed"
        assert report["published"] is False
        assert report["failure_reason"] == "runtime-unavailable"
        assert report["failure_detail"] == "LORE_LIBRARY_MODEL must name an llm/model"
        assert report["run_id"] is None
        assert [note["code"] for note in report["notes"]] == ["run-record-failed"]
        assert "OSError" in report["notes"][0]["detail"]
        assert client.get(f"/v1/libraries/{library_id}").json()["revision"] == revision
        assert client.get(f"/v1/libraries/{library_id}/wiki").json()["items"] == []
        runs_dir = client.app.state.runtime_dir / "runs"
        assert not runs_dir.exists() or not list(runs_dir.glob("compile-*.json"))


def test_a_plan_that_is_an_empty_object_reports_the_missing_fields_and_one_call(compiled):
    """An empty JSON object is a legal object with missing fields: it is a structural fault of the
    plan, reported with the fields it lacks and the one call that was made (no plan retry)."""
    client, library_id, model, paths = compiled
    model.replies = {"plan": "{}"}

    report = generate(client, library_id).json()

    assert report["status"] == "failed"
    assert report["published"] is False
    assert report["failure_reason"] == "compile-plan-invalid"
    assert report["errors"] == [
        {"path": "", "code": "invalid-plan", "detail": "articles, drop, not_covered must be lists"}
    ]
    assert report["model_calls"] == 3
    assert model.labels == ["read-source", "read-source", "plan"]
    for field in ("articles", "drop", "not_covered"):
        assert field in report["failure_detail"]
    assert "两次" not in report["failure_detail"]


# -- a source the knowledge network holds back stays out of the compile (#557) ----------------


class StubNetwork:
    """A network service that says per source whether it is effective, as the test scripts it."""

    def __init__(self, effective=()):
        self.effective = set(effective)

    def source_approval(self, library_id, source_id, version):
        return {"effective": source_id in self.effective, "network_ids": []}


def source_ids(client, library_id):
    """The id of each raw file, by path: what the admission is asked with."""
    return {
        item["path"]: item["id"] for item in client.get(f"/v1/libraries/{library_id}/sources").json()["items"]
    }


def compile_effective(client, library_id, model, stub, paths):
    """A compile with the admission holding back every source not in ``stub.effective``."""
    client.app.state.network = SimpleNamespace(service=stub)
    model.replies = {
        "plan": plan_reply(paths),
        f"write:{SLUG}": write_reply(paths),
    }
    return generate(client, library_id).json()


def test_a_pending_source_stays_out_of_the_model_input_and_the_article(compiled):
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]]})  # the second upload still waits for approval

    report = compile_effective(client, library_id, model, stub, [paths[0]])

    assert report["published"] is True
    for prompt in model.prompts.values():
        assert "加班需要部门负责人批准" not in prompt  # the pending text never reaches the model
    article = client.get(f"/v1/libraries/{library_id}/wiki/{SLUG}.md").json()
    assert all(check["path"] != paths[1] for check in article["checks"])
    assert paths[1] not in article["frontmatter"]["sources"]


def test_a_source_approved_later_enters_at_the_next_compile(compiled):
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]]})
    report = compile_effective(client, library_id, model, stub, [paths[0]])
    assert report["published"] is True

    model.labels.clear()
    stub.effective.add(ids[paths[1]])  # every network has approved it now
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"  # the article of the first source is updated
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply(paths),  # the update now covers both sources
    }
    report = generate(client, library_id).json()

    assert report["published"] is True
    article = client.get(f"/v1/libraries/{library_id}/wiki/{SLUG}.md").json()
    assert [check["path"] for check in article["checks"]] == list(paths)
    assert model.labels == ["read-source", "plan", f"write:{SLUG}"]
    assert OVERTIME in model.prompts["read-source"]
    assert ATTENDANCE.splitlines()[0] in model.prompts[f"write:{SLUG}"]


def test_a_citation_of_a_pending_source_is_repaired_away(compiled):
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]]})
    client.app.state.network = SimpleNamespace(service=stub)
    model.replies = {
        "plan": plan_reply([paths[0]]),
        f"write:{SLUG}": write_reply(paths),  # the model cites the pending source all the same
        f"write:{SLUG}:repair": write_reply([paths[0]]),
    }

    report = generate(client, library_id).json()

    assert report["published"] is True
    assert report["articles"][0]["attempts"] == 2  # one refused write and the repair that passed
    assert model.labels == ["read-source", "plan", f"write:{SLUG}", f"write:{SLUG}:repair"]
    article = client.get(f"/v1/libraries/{library_id}/wiki/{SLUG}.md").json()
    assert all(check["path"] != paths[1] for check in article["checks"])


def test_revoking_a_source_rewrites_the_article_and_the_relations_without_it(compiled):
    """An article citing a source the admission holds back is stale: the next compile rewrites it
    without the citation, and the relations file keeps no row of the held-back source (#557)."""
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]], ids[paths[1]]})
    report = compile_effective(client, library_id, model, stub, paths)
    assert report["published"] is True
    library = client.app.state.libraries.get(library_id)
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").split("\n")
        if line
    ]
    assert [row["path"] for row in rows if row["kind"] == "article-cites-source"] == list(paths)

    stub.effective.discard(ids[paths[1]])  # the approval is undone
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"
    plan["articles"][0]["sources"] = [paths[0]]  # the plan only sees the effective source
    model.replies = {
        "plan": json.dumps(plan, ensure_ascii=False),
        f"write:{SLUG}": write_reply([paths[0]]),
    }
    report = generate(client, library_id).json()

    assert report["published"] is True
    assert report["survey"]["stale"] == 1  # the article citing the held-back source is forced
    article = client.get(f"/v1/libraries/{library_id}/wiki/{SLUG}.md").json()
    assert all(check["path"] != paths[1] for check in article["checks"])
    assert paths[1] not in article["frontmatter"]["sources"]
    rows = [
        json.loads(line)
        for line in library.read_bytes("lore/relations.jsonl").decode("utf-8").split("\n")
        if line
    ]
    assert rows
    assert all(row.get("path") != paths[1] for row in rows)


def assert_private_conflict(report, revoked):
    assert not report["skipped"]
    assert report["errors"] == [{"code": "source-not-effective", "path": "plan", "detail": ""}]
    assert revoked not in json.dumps(report) and SLUG not in json.dumps(report)


def test_a_source_that_loses_approval_while_compiling_is_not_published(compiled):
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]], ids[paths[1]]})
    client.app.state.network = SimpleNamespace(service=stub)

    def revoke():
        stub.effective.discard(ids[paths[1]])  # the approval is undone while the model runs

    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    model.hand = {f"write:{SLUG}": revoke}

    report = generate(client, library_id).json()

    assert report["published"] is False
    assert_private_conflict(report, paths[1])
    assert report["status"] == "failed"  # nothing else was planned, so nothing is published


def test_manual_compile_reads_then_writes_selected_ranges(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", "36")
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["ranges"] = {path: [[1, 1]] for path in paths}
    plan["not_covered"] = [{"path": paths[0], "start_line": 3, "end_line": 3, "reason": "暂缓"}]
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": write_reply(paths)}
    assert model.labels == []
    report = generate(client, library_id).json()
    assert model.labels == ["read-source"] * 3 + ["plan", f"write:{SLUG}"]
    assert report["published"]
    assert report["model_calls"] == 5
    assert report["usage"]["input_tokens"] == 50
    assert "原文线索" in model.prompts["plan"]
    assert "加班每天不超过" not in model.prompts[f"write:{SLUG}"]
    assert generate(client, library_id).json()["model_calls"] == 0


@pytest.mark.parametrize("stage", ["plan", f"write:{SLUG}"])
def test_revocation_prevents_the_next_model_call(compiled, stage):
    client, library_id, model, paths = compiled
    ids = source_ids(client, library_id)
    stub = StubNetwork(set(ids.values()))
    client.app.state.network = SimpleNamespace(service=stub)
    model.hand[stage] = lambda: stub.effective.remove(ids[paths[1]])
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths, quote_ok=False)}
    report = generate(client, library_id).json()
    assert not report["published"]
    assert_private_conflict(report, paths[1])
    assert model.labels[-1] == stage
    assert not (library_of(client, library_id).path / f"wiki/references/{SLUG}.md").exists()


def test_retry_reads_only_the_failed_range(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    monkeypatch.setenv("LORE_LIBRARY_COMPILE_INPUT_CHARS", "36")
    original = model.complete

    def fail_second(request):
        reply = original(request)
        if len(model.labels) == 2:
            return ModelResponse("[]", reply.usage, reply.record)
        return reply

    model.complete = fail_second
    report = generate(client, library_id).json()
    assert report["status"] == "failed" and not report["published"]
    assert report["errors"][0]["detail"] == "L3-L3: invalid_reply"
    assert model.labels == ["read-source"] * 3
    model.complete = original
    model.labels.clear()
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["ranges"] = {p: [[1, 1]] for p in paths}
    plan["not_covered"] = [{"path": paths[0], "start_line": 3, "end_line": 3, "reason": "暂缓"}]
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"]
    assert model.labels == ["read-source", "plan", f"write:{SLUG}"]
    assert model.prompts["read-source"].startswith("L3|")


def test_incremental_reanalyzes_a_changed_cited_source(compiled):
    client, library_id, model, paths = compiled
    compile_single_article(client, library_id, model, paths)
    library = library_of(client, library_id)
    raw = library.path / paths[0]
    original = raw.read_text()
    body = ATTENDANCE.replace("八小时", "七小时")
    raw.write_text(
        original.replace("八小时", "七小时").replace(
            hashlib.sha256(ATTENDANCE.encode()).hexdigest(), hashlib.sha256(body.encode()).hexdigest()
        )
    )
    model.labels.clear()
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"
    model.replies = {
        "plan": json.dumps(plan),
        f"write:{SLUG}": write_reply(paths).replace("八小时", "七小时"),
    }
    report = generate(client, library_id).json()
    assert model.labels == ["read-source", "plan", f"write:{SLUG}"]
    assert "七小时" in model.prompts["read-source"]
    assert report["published"]
    assert generate(client, library_id).json()["model_calls"] == 0


def test_hand_edit_before_writing_is_preserved(compiled):
    client, library_id, model, paths = compiled
    library = library_of(client, library_id)
    path = f"wiki/references/{SLUG}.md"
    model.hand = {"plan": lambda: overwrite(library, path, "手写版本。")}
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
    report = generate(client, library_id).json()
    assert model.labels == ["read-source", "read-source", "plan"]
    assert not report["published"]
    assert library.read_bytes(path).decode() == "手写版本。"


@pytest.mark.parametrize("cached", [False, True])
def test_new_material_can_reuse_old_evidence_without_backfill(compiled, cached):
    from lore_library.files_source_reading import discard_reading

    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    if not cached:
        for source_id in source_ids(client, library_id).values():
            discard_reading(library, source_id)
    new_path = upload_source(client, library_id, "leave.md", "请假要提前一天申请。\n")
    paths.append(new_path)
    plan = json.loads(plan_reply(paths))
    item = plan["articles"][0]
    item["action"] = "update"
    if cached:
        item["ranges"] = {path: [[1, 1]] for path in paths}
    model.labels.clear()
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": write_reply(paths)}
    report = generate(client, library_id).json()
    assert report["published"]
    assert model.labels == ["read-source", "plan", f"write:{SLUG}"]
    assert "请假" in model.prompts["read-source"]
    assert "全职员工" in model.prompts[f"write:{SLUG}"]
    assert report["articles"][0]["citations"] == 3
    assert generate(client, library_id).json()["model_calls"] == 0


def after_relations(client, monkeypatch, change):
    hooks = client.app.state.hooks
    relations = hooks.relations_bytes

    def change_after_relations(*args, **kwargs):
        result = relations(*args, **kwargs)
        change()
        return result

    monkeypatch.setattr(hooks, "relations_bytes", change_after_relations)


def revoke_at_commit(client, monkeypatch, stub, source_id):
    after_relations(client, monkeypatch, lambda: stub.effective.remove(source_id))


@pytest.mark.parametrize("stage", ["plan", "repair", "publish", "commit", "allowed"])
def test_old_article_evidence_is_checked_through_publication(compiled, stage, monkeypatch):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    target = f"wiki/references/{SLUG}.md"
    original = library.read_bytes(target)
    new = upload_source(client, library_id, "leave.md", "请假要提前一天申请。\n")
    ids = source_ids(client, library_id)
    stub = StubNetwork(set(ids.values()))
    client.app.state.network = SimpleNamespace(service=stub)
    plan = json.loads(plan_reply([new]))
    plan["articles"][0]["action"] = "update"
    write = f"write:{SLUG}"
    valid = one_article_reply(new, "请假要提前一天申请。")
    model.replies = {
        "plan": json.dumps(plan),
        write: "bad" if stage == "repair" else valid,
        f"{write}:repair": valid,
    }
    model.prompts.clear()
    if stage == "commit":
        revoke_at_commit(client, monkeypatch, stub, ids[paths[1]])
    elif stage != "allowed":
        model.hand["plan" if stage == "plan" else write] = lambda: stub.effective.remove(ids[paths[1]])
    report = generate(client, library_id).json()
    if stage == "allowed":
        assert OVERTIME.strip() in model.prompts[write]
        assert report["published"] and library.read_bytes(target) != original
        return
    if stage == "plan":
        assert write not in model.prompts
    if stage == "repair":
        assert f"{write}:repair" not in model.prompts
    assert not report["published"]
    assert_private_conflict(report, paths[1])
    assert library.read_bytes(target) == original


def test_uncited_line_retry_keeps_last_published_baseline(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    target = f"wiki/references/{SLUG}.md"
    original = library.read_bytes(target)
    raw = library.path / paths[0]
    raw.write_text(raw.read_text().replace("两小时", "三小时"))
    model.labels.clear()
    model.replies = {"plan": "{}"}
    assert not generate(client, library_id).json()["published"]
    assert model.labels == ["read-source", "plan"]
    assert library.read_bytes(target) == original
    model.labels.clear()
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": write_reply(paths)}
    assert generate(client, library_id).json()["published"]
    assert model.labels == ["plan", f"write:{SLUG}"]
    assert generate(client, library_id).json()["model_calls"] == 0


def test_article_without_source_versions_does_not_trigger_backfill(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    target = f"wiki/references/{SLUG}.md"
    text = library.read_bytes(target).decode()
    legacy = frontmatter.replace(text, {"lore_source_versions": None})
    assert legacy != text
    overwrite(library, target, legacy)
    model.labels.clear()
    report = generate(client, library_id).json()
    assert report["status"] == "completed" and model.labels == []
    assert library.read_bytes(target).decode() == legacy


@pytest.mark.parametrize("network", [False, True], ids=["personal", "network"])
def test_superseded_old_evidence_in_update_and_repair(compiled, network):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    ids = source_ids(client, library_id)
    mark_superseded(library, paths[1], paths[0])
    write = f"write:{SLUG}"
    if network:
        stub = StubNetwork(set(ids.values()))
        client.app.state.network = SimpleNamespace(service=stub)
        model.hand[write] = lambda: stub.effective.remove(ids[paths[1]])

    plan = json.loads(plan_reply(paths[:1]))
    plan["articles"][0]["action"] = "update"
    model.prompts.clear()
    model.replies = {
        "plan": json.dumps(plan),
        write: "bad",
        f"{write}:repair": write_reply(paths[:1]),
    }
    report = generate(client, library_id).json()
    for label in (write, f"{write}:repair"):
        assert (OVERTIME.strip() in model.prompts[label]) == (not network)
    assert report["published"]
    assert OVERTIME.strip() not in library.read_bytes(f"wiki/references/{SLUG}.md").decode()
    assert generate(client, library_id).json()["model_calls"] == 0


@pytest.mark.parametrize(
    "mode",
    ["revoked", "superseded", "mixed", "concurrent", "missing", "link", "backlink", "inline", "metadata"],
)
def test_network_plan_handles_hidden_article_by_temporary_target(compiled, mode):
    client, library_id, model, paths = compiled
    secret = OVERTIME.strip()
    hidden = "overtime-rules"
    target = f"wiki/references/{hidden}.md"
    write = f"write:{SLUG}"
    first = json.loads(write_reply(paths[:1]))
    second = json.loads(one_article_reply(paths[1], secret, title=secret, summary=secret))
    if mode == "link":
        first["see_also"] = [{"slug": hidden, "note": "链接文本", "back_note": "正向注释"}]
    if mode == "backlink":
        second["see_also"] = [{"slug": SLUG, "note": "考勤", "back_note": "反链注释"}]
    if mode == "metadata":
        first["summary"] = f"[[{hidden}|链接文本]]"
        first["title"] = f"[链接文本](../references/{hidden}.md)"
    if mode == "inline":
        first["body"] += f"[[{hidden}|链接文本]]"
    model.replies = {
        "plan": json.dumps(two_article_plan(paths)),
        write: json.dumps(first),
        f"write:{hidden}": json.dumps(second),
    }
    assert generate(client, library_id).json()["published"]
    library = library_of(client, library_id)
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]]})
    client.app.state.network = SimpleNamespace(service=stub)
    if mode == "superseded":
        stub.effective.add(ids[paths[1]])
        mark_superseded(library, paths[1], paths[0])
    if mode == "mixed":
        text = library.read_bytes(target).decode()
        overwrite(library, target, frontmatter.replace(text, {"sources": paths[:1]}))
    originals = [library.read_bytes(path) for path in paths]
    original = library.read_bytes(target)
    linked = mode in ("link", "backlink", "inline", "metadata")
    if linked:
        assert hidden in library.read_bytes(f"wiki/references/{SLUG}.md").decode()
    tokens = []

    def reply_to_plan():
        prompt = model.prompts["plan"]
        (line,) = [line for line in prompt.splitlines() if "须更新或删除" in line]
        token = line.removeprefix("- ").split("，")[0]
        assert line == f"- {token}，须更新或删除"
        tokens.append(token)
        plan = json.loads(plan_reply(paths[:1]))
        plan["articles"][0]["action"] = "update"
        if mode != "missing":
            plan["articles"][0]["reason"] = f"替代 {token}"
            plan["drop"] = [{"slug": token, "reason": "清理"}]
        model.replies["plan:retry"] = json.dumps(plan)

    model.prompts.clear()
    model.hand = {"plan": reply_to_plan}
    if mode == "concurrent":
        model.hand[write] = lambda: overwrite(library, target, "手工修改。")
    model.replies = {"plan": "bad", write: "bad", f"{write}:repair": write_reply(paths[:1])}
    report = generate(client, library_id).json()
    assert len(tokens) == 1 and "plan:retry" in model.prompts
    for label, prompt in model.prompts.items():
        assert all(value not in prompt for value in (secret, hidden, paths[1]))
        assert prompt.count(tokens[0]) == int(label.startswith("plan"))
        assert all(text not in prompt for text in ("链接文本", "正向注释", "反链注释"))
        if label.startswith("write"):
            assert ("# 现有文章的全文" in prompt) == (not linked)
    if mode == "missing":
        assert not report["published"] and library.read_bytes(target) == original
        assert report["errors"][0]["code"] == "flagged-article-missing"
        return
    assert report["published"] and f"{write}:repair" in model.prompts
    if mode == "concurrent":
        assert library.read_bytes(target).decode() == "手工修改。"
        assert not report["dropped"]
    else:
        assert report["dropped"] == [{"slug": "", "path": "", "reason": "已删除不可见文章"}]
        assert [library.read_bytes(path) for path in paths] == originals
        assert library.read_bytes(f"wiki/references/{SLUG}.md")
        assert all(
            value not in json.dumps(report, ensure_ascii=False)
            for value in (hidden, secret, paths[1], tokens[0])
        )
        assert not (library.path / target).exists()


@pytest.mark.parametrize("stage", ["plan:retry", "plan", "repair", "publish", "commit"])
def test_network_catalog_revoked_during_compile(compiled, stage, monkeypatch):
    client, library_id, model, paths = compiled
    library = compile_pair(client, library_id, model, paths)
    target = f"wiki/references/{SLUG}.md"
    original = flag_article(library, target)
    ids = source_ids(client, library_id)
    stub = StubNetwork(set(ids.values()))
    client.app.state.network = SimpleNamespace(service=stub)
    write = f"write:{SLUG}"
    plan = json.loads(plan_reply(paths[:1]))
    plan["articles"][0]["action"] = "update"
    model.labels.clear()
    model.prompts.clear()
    trigger = "plan" if stage.startswith("plan") else write
    if stage == "commit":
        revoke_at_commit(client, monkeypatch, stub, ids[paths[1]])
    else:
        model.hand[trigger] = lambda: stub.effective.remove(ids[paths[1]])
    model.replies = {
        "plan": "bad" if stage == "plan:retry" else json.dumps(plan),
        write: "bad" if stage == "repair" else write_reply(paths[:1]),
    }
    report = generate(client, library_id).json()
    assert "overtime-rules" in model.prompts["plan"]
    assert model.labels[-1] == trigger
    assert not report["published"] and library.read_bytes(target).decode() == original
    assert report["failure_reason"] != "internal-error"
    if stage != "plan:retry":
        assert report["skipped"] == [{"slug": SLUG, "path": target, "code": "source-not-effective"}]


def test_network_rewrites_mixed_article_from_admitted_source_only(compiled):
    client, library_id, model, paths = compiled
    library = compile_single_article(client, library_id, model, paths)
    ids = source_ids(client, library_id)
    stub = StubNetwork({ids[paths[0]]})
    client.app.state.network = SimpleNamespace(service=stub)
    write = f"write:{SLUG}"
    model.prompts.clear()
    model.labels.clear()
    tokens = []

    def update():
        (line,) = [line for line in model.prompts["plan"].splitlines() if "须更新或删除" in line]
        token = line.removeprefix("- ").split("，")[0]
        tokens.append(token)
        plan = json.loads(plan_reply(paths[:1]))
        plan["articles"][0].update(slug=token, action="update", reason=token)
        model.replies["plan"] = json.dumps(plan)

    model.hand["plan"] = update
    model.replies = {write: "bad", f"{write}:repair": write_reply(paths[:1])}
    report = generate(client, library_id).json()
    assert report["published"] and report["articles"][0]["slug"] == SLUG
    assert model.labels == ["plan", write, f"{write}:repair"]
    for label, prompt in model.prompts.items():
        assert SLUG not in prompt and OVERTIME.strip() not in prompt and paths[1] not in prompt
        assert "全职员工的工作时间、请假和加班规定" not in prompt
        if label != "plan":
            assert tokens[0] not in prompt and ATTENDANCE.splitlines()[0] in prompt
    text = library.read_bytes(f"wiki/references/{SLUG}.md").decode()
    assert tokens[0] not in text and paths[1] not in text
    assert frontmatter.load(frontmatter.split(text)[0])["sources"] == paths[:1]


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("stage", ["allow", "plan", "plan:retry", "commit", "version", "commit-version"])
def test_network_drop_requires_the_plan_inputs_through_commit(compiled, monkeypatch, mixed, stage):
    client, library_id, model, paths = compiled
    library = compile_pair(client, library_id, model, paths)
    target = f"wiki/references/{SLUG}.md"
    other = "wiki/references/overtime-rules.md"
    original = flag_article(library, target)
    before = library.read_bytes(other)
    ids = source_ids(client, library_id)
    stub = StubNetwork(set(ids.values()))
    client.app.state.network = SimpleNamespace(service=stub)
    secret = "加班的批准。"
    plan = {"articles": [], "drop": [{"slug": SLUG, "reason": secret}], "not_covered": []}
    if mixed:
        item = two_article_plan(paths)["articles"][1]
        item["action"] = "update"
        plan["articles"].append(item)
    model.labels.clear()
    model.replies = {
        "plan": "bad" if stage == "plan:retry" else json.dumps(plan),
        "plan:retry": json.dumps(plan),
        "write:overtime-rules": one_article_reply(paths[1], OVERTIME.strip()),
    }
    if stage == "commit":
        revoke_at_commit(client, monkeypatch, stub, ids[paths[1]])
    elif stage in ("version", "commit-version"):
        versions = library.source_versions()
        monkeypatch.setattr(library, "source_versions", lambda: versions.copy())

        def change_version():
            versions[paths[1]] += 1

        if stage == "version":
            model.hand["plan"] = change_version
        else:
            after_relations(client, monkeypatch, change_version)
    elif stage != "allow":
        model.hand[stage] = lambda: stub.effective.remove(ids[paths[1]])
    report = generate(client, library_id).json()
    assert secret in model.prompts["plan"]
    if stage == "allow":
        assert report["published"] and not (library.path / target).exists()
        assert bool(report["articles"]) == mixed
        return
    assert not report["published"] and not report["dropped"]
    assert report["failure_reason"] != "internal-error"
    assert secret not in json.dumps(report, ensure_ascii=False)
    assert library.read_bytes(target).decode() == original and library.read_bytes(other) == before
    if not stage.startswith("commit"):
        assert model.labels == (["plan", "plan:retry"] if stage == "plan:retry" else ["plan"])


@pytest.mark.parametrize("entry", ["api", "page"])
@pytest.mark.parametrize("case", ["plan", "commit", "token", "both", "actual", "forged"])
def test_network_report_and_drop_targets(compiled, monkeypatch, entry, case):
    client, library_id, model, paths = compiled
    client.base_url = "http://127.0.0.1"
    library = compile_pair(client, library_id, model, paths)
    a = f"wiki/references/{SLUG}.md"
    b = "wiki/references/overtime-rules.md"
    ids = source_ids(client, library_id)
    originals = [library.read_bytes(path) for path in paths]
    mixed = case in ("plan", "commit")
    marker = "shift-limit-731"
    reason = "仅限夜班使用的合成规则"
    if mixed:
        text = library.read_bytes(b).decode()
        library.apply(
            {b: frontmatter.replace(text, {"summary": marker + reason}).encode()}, "ingest", "summary"
        )
        flag_article(library, a)
    stub = StubNetwork(set(ids.values()) if mixed else {ids[paths[0]]})
    client.app.state.network = SimpleNamespace(service=stub)

    def reply():
        prompt = model.prompts["plan"]
        plan = {"articles": [], "drop": [], "not_covered": []}
        if mixed:
            assert marker in prompt and reason in prompt
            item = two_article_plan(paths)["articles"][0]
            item.update(slug=marker, reason=reason)
            plan["articles"].append(item)
            slug = SLUG
            if case == "plan":
                stub.effective.remove(ids[paths[1]])
        else:
            assert "overtime-rules" not in prompt and paths[1] not in prompt
            (line,) = [line for line in prompt.splitlines() if "须更新或删除" in line]
            token = line.removeprefix("- ").split("，")[0]
            if case == "both":
                plan["drop"].append({"slug": SLUG, "reason": "合并考勤条目"})
            slug = {"token": token, "both": token, "actual": "overtime-rules", "forged": token + "0"}[case]
        plan["drop"].append({"slug": slug, "reason": reason})
        model.replies["plan"] = json.dumps(plan)

    model.hand["plan"] = reply
    model.replies = {f"write:{marker}": write_reply(paths[:1])}
    if case == "commit":
        revoke_at_commit(client, monkeypatch, stub, ids[paths[1]])
    runs = client.app.state.runtime_dir / "runs"
    previous = set(runs.glob("compile-*.json"))
    before = library.revision(), library.read_bytes(a), library.read_bytes(b)
    response = (
        generate(client, library_id)
        if entry == "api"
        else client.post(f"/page/libraries/{library_id}/compile", headers={"Sec-Fetch-Site": "same-origin"})
    )
    assert response.status_code == 200
    (record,) = set(runs.glob("compile-*.json")) - previous
    report = json.loads(record.read_text())
    if case == "both":
        assert not (library.path / a).exists()
    else:
        assert library.read_bytes(a) == before[1]
    if case in ("token", "both"):
        expected = [{"slug": "", "path": "", "reason": "已删除不可见文章"}]
        if case == "both":
            expected.insert(0, {"slug": SLUG, "path": a, "reason": "合并考勤条目"})
        assert report["dropped"] == expected
        if entry == "api":
            assert response.json()["dropped"] == expected
        report.pop("calls")
        for value in ("overtime-rules", paths[1], OVERTIME.strip(), reason):
            assert value not in response.text and value not in json.dumps(report, ensure_ascii=False)
        assert [library.read_bytes(path) for path in paths] == originals
        assert report["published"] and not (library.path / b).exists()
        assert library.revision() == before[0] + 1
        return
    assert not report["published"] and not report["dropped"]
    assert report["failure_reason"] == "compile-plan-invalid"
    assert library.revision() == before[0] and library.read_bytes(b) == before[2]
    assert not (library.path / f"wiki/references/{marker}.md").exists()
    assert not report["skipped"]
    for value in (marker, reason):
        assert value not in response.text and value not in json.dumps(report["errors"], ensure_ascii=False)


@pytest.mark.parametrize("entry", ["page", "api"])
@pytest.mark.parametrize(
    "case", ["timeout", "exception", "record", "duplicate", "missing", "joint", "refused"]
)
def test_network_failure_visibility(compiled, monkeypatch, entry, case):
    from lore_library.runs import Run

    client, library_id, model, paths = compiled
    client.base_url = "http://127.0.0.1"
    library = compile_pair(client, library_id, model, paths)
    a = f"wiki/references/{SLUG}.md"
    b = "wiki/references/overtime-rules.md"
    flag_article(library, a)
    ids = source_ids(client, library_id)
    stub = StubNetwork(set(ids.values()))
    client.app.state.network = SimpleNamespace(service=stub)
    marker = "overtime-rules"
    hidden = case in ("duplicate", "missing", "joint")
    if hidden:
        stub.effective.remove(ids[paths[1]])

    def plan():
        prompt = model.prompts["plan"]
        item = two_article_plan(paths)["articles"][0]
        item.update(action="update", reason=marker)
        reply = dict(articles=[item], drop=[], not_covered=[])
        if hidden:
            assert marker not in prompt
            (line,) = [line for line in prompt.splitlines() if "须更新或删除" in line]
            token = line.removeprefix("- ").split("，")[0]
            drop = dict(slug=token, reason="清理")
            if case == "duplicate":
                reply["drop"] = [drop, drop]
            if case == "joint":
                reply["drop"] = [drop]
                reply["articles"].append(dict(item, slug=token))
        elif case != "refused":
            assert marker in prompt
            overwrite(library, a, "手写")
            reply["articles"].append(dict(item, action="create", slug="new-article"))
        model.replies["plan"] = json.dumps(reply)

    def fail():
        stub.effective.remove(ids[paths[1]])
        if case == "timeout":
            raise ModelError("runtime-unavailable", marker)
        raise RuntimeError(marker)

    def broken_record(self, fields):
        stub.effective.remove(ids[paths[1]])
        raise OSError(marker)

    model.hand = {"plan": plan}
    model.replies = {f"write:{SLUG}": marker, f"write:{SLUG}:repair": marker, "write:new-article": marker}
    if case in ("timeout", "exception"):
        model.hand["write:new-article"] = fail
    if case == "record":
        monkeypatch.setattr(Run, "finish", broken_record)
    runs = client.app.state.runtime_dir / "runs"
    existing = set(runs.glob("compile-*.json"))
    original = library.read_bytes(b)
    response = (
        generate(client, library_id)
        if entry == "api"
        else client.post(f"/page/libraries/{library_id}/compile", headers={"Sec-Fetch-Site": "same-origin"})
    )
    assert response.status_code == 200 and marker not in response.text
    assert library.read_bytes(b) == original
    assert not (library.path / "wiki/references/new-article.md").exists()
    records = set(runs.glob("compile-*.json")) - existing
    if case == "record":
        assert not records
        if entry == "api":
            assert {"code": "run-record-failed", "detail": ""} in response.json()["notes"]
    else:
        (record,) = records
        report = json.loads(record.read_text())
        report.pop("calls")
        assert marker not in json.dumps(report) and not report["published"]
        if hidden:
            code = {
                "duplicate": "duplicate-drop",
                "missing": "flagged-article-missing",
                "joint": "drop-and-update",
            }
            assert code[case] in [error["code"] for error in report["errors"]]
        elif case == "refused":
            assert report["not_accepted"][0]["errors"]
        else:
            assert {"slug": SLUG, "path": a, "code": "changed-during-compile"} in report["skipped"]
    if not hidden and case != "refused":
        assert library.read_bytes(a) == "手写".encode()
        assert SLUG in response.text
        if entry == "page" and case in ("timeout", "exception"):
            assert "没通过 1 篇" in response.text
        if case in ("timeout", "exception"):
            assert len(report["skipped"]) == 1


@pytest.mark.parametrize("entry", ["api", "page"])
@pytest.mark.parametrize("case", ["unchanged", "revoked", "index", "revoked-index"])
def test_network_publication_counts(compiled, monkeypatch, entry, case):
    client, library_id, model, paths = compiled
    client.base_url = "http://127.0.0.1"
    library = compile_pair(client, library_id, model, paths)
    ids = source_ids(client, library_id)
    stub = StubNetwork(set(ids.values()))
    client.app.state.network = SimpleNamespace(service=stub)
    marker = "index-error-overtime-rules"
    target = f"wiki/references/{SLUG}.md"
    if case != "unchanged":
        flag_article(library, target)
    before = library.revision()
    original = library.read_bytes(target)
    model.labels.clear()
    plan = json.loads(plan_reply(paths[:1]))
    plan["articles"][0]["action"] = "update"
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": write_reply(paths[:1])}

    def refresh(library):
        if case.startswith("revoked"):
            stub.effective.remove(ids[paths[1]])
        if case.endswith("index"):
            raise OSError(marker)
        return "updated"

    monkeypatch.setattr(client.app.state.hooks, "refresh_search_index", refresh)
    runs = client.app.state.runtime_dir / "runs"
    previous = set(runs.glob("compile-*.json"))
    response = (
        generate(client, library_id)
        if entry == "api"
        else client.post(f"/page/libraries/{library_id}/compile", headers={"Sec-Fetch-Site": "same-origin"})
    )
    assert response.status_code == 200 and marker not in response.text
    (record,) = set(runs.glob("compile-*.json")) - previous
    report = json.loads(record.read_text())
    report.pop("calls")
    assert marker not in json.dumps(report) and report["status"] == "completed"
    assert not report["errors"] and report["failure_detail"] is None
    if entry == "api":
        assert response.json()["articles"] == report["articles"]
        assert not response.json()["errors"] and response.json()["failure_detail"] is None
    if case == "unchanged":
        assert model.labels == [] and not report["published"] and library.revision() == before
        assert library.read_bytes(target) == original and "invalid-reading" not in response.text
        return
    assert report["published"] and library.revision() == before + 1
    assert library.read_bytes(target) != original and len(report["articles"]) == 1
    if case.startswith("revoked"):
        assert SLUG not in json.dumps(report) and SLUG not in response.text
    if entry == "page":
        assert "写了 1 篇" in response.text
    assert report["index_status"] == ("failed" if case.endswith("index") else "updated")
