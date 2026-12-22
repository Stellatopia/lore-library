"""The compile of the Wiki over ``files`` (LL-L4b-2 #141), the main path with a scripted model.

No real model is called: one object answers per ``label``, as the design asks the tests to do.
"""

import json

import pytest
from files_tools import service

from lore_library.knowledge.llm import ModelResponse
from lore_library.runtime_locks import LOCKS

ATTENDANCE = "全职员工每个工作日工作八小时。\n\n加班每天不超过两小时。\n"
OVERTIME = "加班需要部门负责人批准。\n"
SLUG = "attendance-policy"


class ScriptedModel:
    """The model of the test: one written answer per ``label``, and the labels of every call."""

    def __init__(self, replies):
        self.replies = dict(replies)
        self.labels = []

    def complete(self, request):
        self.labels.append(request.label)
        text = self.replies[request.label]
        return ModelResponse(
            text=text,
            usage={"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 0, "cached_tokens": None},
            record={"label": request.label, "outcome": "ok"},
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


def test_the_main_path_compiles_two_sources_into_one_article(compiled):
    client, library_id, model, paths = compiled
    revision_before = client.get(f"/v1/libraries/{library_id}").json()["revision"]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}

    answer = generate(client, library_id)

    assert answer.status_code == 200
    report = answer.json()
    assert report["status"] == "completed"
    assert report["published"] is True
    assert report["model_calls"] == 2
    assert model.labels == ["plan", f"write:{SLUG}"]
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
    assert run["kind"] == "compile" and len(run["calls"]) == 2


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
    assert model.labels == ["plan", f"write:{SLUG}", f"write:{SLUG}:repair"]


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
