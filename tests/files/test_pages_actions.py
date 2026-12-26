"""The action pages of the ``files`` storage (LL-L10a-2): create a library, upload, compile and
ask from a page, and the same-origin rule of their POST.

No database, no browser, no real model: a scripted model answers, QMD replays its JSON, and the
PDF is generated as ``tests/test_pdf_extract.py`` generates one.
"""

import json
import re

import pytest
from fastapi.testclient import TestClient
from test_ask import LEAVE, answer_json, article, wiki_hit, write_article
from test_ask import ScriptedModel as AskModel
from test_files_search import SearchQmd, upload
from test_pdf_extract import HELVETICA, pdf, text
from test_wiki_generate import ScriptedModel as CompileModel
from test_wiki_generate import one_article_reply, two_article_plan, write_reply

from files.files_tools import library_root, no_database, runtime_dir
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.runtime_locks import LOCKS

SAME = {"Sec-Fetch-Site": "same-origin"}
ATTENDANCE = "全职员工每个工作日工作八小时。\n"
OVERTIME = "加班需要部门负责人批准。\n"


def make_client(tmp_path, monkeypatch, **overrides):
    no_database(monkeypatch)
    library_root(tmp_path).mkdir()
    app = create_app(
        storage=FILES,
        library_root=library_root(tmp_path),
        runtime_dir=runtime_dir(tmp_path),
        **overrides,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def post(client, path, **kwargs):
    headers = {**SAME, **kwargs.pop("headers", {})}
    return client.post(path, headers=headers, **kwargs)


@pytest.fixture
def ask_env(tmp_path, monkeypatch):
    fake = SearchQmd()
    model = AskModel()
    with make_client(tmp_path, monkeypatch, qmd=fake, model=model) as client:
        made = client.post("/v1/libraries", json={"name": "attendance", "title": "考勤和休假"})
        library_id = made.json()["id"]
        paths = [upload(client, library_id, "leave.md", LEAVE)]
        library = client.app.state.libraries.get(library_id)
        write_article(library, article(paths))
        wiki_hit(library, fake)
        yield client, library_id, model, paths


def test_ask_page_shows_the_four_statuses_and_the_references(ask_env):
    client, library_id, model, _ = ask_env
    url = f"/page/libraries/{library_id}/ask"
    question = "年假有几天？"

    # grounded: the page says so and lists the same number of references as the JSON interface
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    api = client.post(f"/v1/libraries/{library_id}/ask", json={"question": question}).json()
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    response = post(client, url, data={"question": question})
    assert response.status_code == 200, response.text
    assert "有原文依据" in response.text
    assert len(re.findall(r'class="reference"', response.text)) == len(api["references"])
    assert "全职员工每年享有十天年假。" in response.text

    # article_only
    model.replies = [answer_json("answered", "参见年假规定。[A1]")]
    page = post(client, url, data={"question": question}).text
    assert "只依据了 Wiki 文章" in page
    assert "用到的文章" in page

    # insufficient_evidence
    model.replies = [answer_json("insufficient_evidence", "", "没有关于年假的规定")]
    page = post(client, url, data={"question": question}).text
    assert "库里的材料不足以回答这个问题" in page

    # failed
    model.replies = [
        answer_json("answered", "年假十天。[E1, E2]"),
        answer_json("answered", "年假十天。[E1, E2]"),
    ]
    page = post(client, url, data={"question": question}).text
    assert "回答没有生成" in page


def test_compile_page_lists_the_refused_article_and_its_reason(tmp_path, monkeypatch):
    model = CompileModel({})
    with make_client(tmp_path, monkeypatch, model=model) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        paths = [
            upload(client, library_id, "attendance.md", ATTENDANCE),
            upload(client, library_id, "overtime.md", OVERTIME),
        ]
        model.replies = {
            "plan": json.dumps(two_article_plan(paths), ensure_ascii=False),
            "write:attendance-policy": write_reply([paths[0]]),
            "write:overtime-rules": one_article_reply(paths[1], "这句引文不在来源里。"),
            "write:overtime-rules:repair": one_article_reply(paths[1], "还是不对的一句。"),
        }
        response = post(client, f"/page/libraries/{library_id}/compile")
        assert response.status_code == 200, response.text
        page = response.text
        assert "写了 1 篇" in page
        assert "没通过 1 篇" in page
        assert "overtime-rules" in page
        assert "quote_not_found" in page
        assert "检索索引" in page


def test_upload_forms_open_the_markdown_and_pdf_source_pages(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        md = post(
            client,
            f"/page/libraries/{library_id}/sources",
            files={"file": ("leave.md", LEAVE.encode("utf-8"), "text/markdown")},
            follow_redirects=False,
        )
        assert md.status_code == 303, md.text
        page = client.get(md.headers["location"])
        assert page.status_code == 200, page.text
        assert "全职员工每年享有十天年假" in page.text

        data = pdf(text((72, HELVETICA, ["Annual Report", "Fiscal Year 2026"])))
        report = post(
            client,
            f"/page/libraries/{library_id}/sources",
            files={"file": ("report.pdf", data, "application/pdf")},
            follow_redirects=False,
        )
        assert report.status_code == 303, report.text
        page = client.get(report.headers["location"])
        assert page.status_code == 200, page.text
        assert "Annual Report" in page.text
        assert "第 1 页" in page.text


def test_form_errors_are_shown_as_pages(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch, model=CompileModel({})) as client:
        assert (
            post(client, "/page/libraries", data={"name": "handbook"}, follow_redirects=False).status_code
            == 303
        )

        duplicate = post(client, "/page/libraries", data={"name": "handbook"})
        assert duplicate.status_code == 409
        assert "状态码：409" in duplicate.text and "duplicate-library-name" in duplicate.text

        invalid = post(client, "/page/libraries", data={"name": "Bad Name"})
        assert invalid.status_code == 422
        assert "状态码：422" in invalid.text and "invalid-input" in invalid.text

        library_id = client.post("/v1/libraries", json={"name": "busy"}).json()["id"]
        assert LOCKS["model"].acquire(blocking=False)
        try:
            busy = post(client, f"/page/libraries/{library_id}/compile")
        finally:
            LOCKS["model"].release()
        assert busy.status_code == 503
        assert "状态码：503" in busy.text and "runtime-busy" in busy.text


def test_page_posts_accept_only_the_same_origin(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        base = "/page/libraries"
        cross = client.post(base, data={"name": "one"}, headers={"Sec-Fetch-Site": "cross-site"})
        assert cross.status_code == 403

        other = client.post(base, data={"name": "two"}, headers={"Origin": "http://evil.example"})
        assert other.status_code == 403

        same = post(client, base, data={"name": "three"}, follow_redirects=False)
        assert same.status_code == 303

        by_origin = client.post(
            base,
            data={"name": "four"},
            headers={"Origin": "http://127.0.0.1"},
            follow_redirects=False,
        )
        assert by_origin.status_code == 303


# ---- uploads and sources that carry validity on the pages: LL-197 -------------------------------


def test_the_upload_form_takes_validity_and_reason(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        response = post(
            client,
            f"/page/libraries/{library_id}/sources",
            files={"file": ("leave.md", LEAVE.encode("utf-8"), "text/markdown")},
            data={"valid_from": "2026-01-01", "valid_until": "2026-12-31", "reason": "年底换版"},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        page = client.get(response.headers["location"]).text
        assert "2026-12-31" in page
        assert "2026-01-01" in page
        assert "年底换版" in page


def test_the_upload_form_shows_a_bad_date_as_an_error_page(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        response = post(
            client,
            f"/page/libraries/{library_id}/sources",
            files={"file": ("leave.md", LEAVE.encode("utf-8"), "text/markdown")},
            data={"valid_until": "2026-13-01"},
        )
        assert response.status_code == 422, response.text
        assert "valid_until" in response.text
        assert "YYYY-MM-DD" in response.text


def test_the_upload_form_takes_a_blank_reason_as_not_filled(tmp_path, monkeypatch):
    """A reason of spaces alone on the form is a reason not filled, not the empty text the API
    refuses: the form is read by hand, a stray space should not cost an error page."""
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        response = post(
            client,
            f"/page/libraries/{library_id}/sources",
            files={"file": ("leave.md", LEAVE.encode("utf-8"), "text/markdown")},
            data={"reason": "   "},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        page = client.get(response.headers["location"]).text
        assert "原因" not in page.split('<details class="frontmatter"', 1)[0]  # no reason line at all


def upload_with_validity(client, library_id):
    response = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={
            "filename": "leave.md",
            "valid_from": "2026-01-01",
            "valid_until": "2026-12-31",
            "reason": "年底换版",
        },
        content=LEAVE.encode("utf-8"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def view_of(client, library_id, source):
    return client.get(f"/page/libraries/{library_id}/view", params={"path": source["path"]}).text


def test_the_source_page_shows_the_validity_outside_the_front_matter(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        source = upload_with_validity(client, library_id)
        page = view_of(client, library_id, source)
        assert "有效期" in page
        assert "2026-01-01" in page and "2026-12-31" in page
        assert "（含当天）" in page
        assert "年底换版" in page
        details_at = page.index('<details class="frontmatter"')
        for mark in ("有效期", "2026-12-31", "年底换版"):
            assert page.index(mark) < details_at  # shown without opening the front matter


def test_the_source_page_of_a_source_without_validity_says_so(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        path = upload(client, library_id, "leave.md", LEAVE)
        page = view_of(client, library_id, {"path": path})
        assert "没填" in page
        assert "lore_valid" not in page.split('<details class="frontmatter"', 1)[0]


def test_a_cleared_valid_until_shows_the_day_that_is_left(tmp_path, monkeypatch):
    with make_client(tmp_path, monkeypatch) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        source = upload_with_validity(client, library_id)
        cleared = client.patch(
            f"/v1/libraries/{library_id}/sources/{source['id']}",
            json={"valid_from": None, "valid_until": None},
        )
        assert cleared.status_code == 200, cleared.text
        page = view_of(client, library_id, source)
        assert "没填" in page
        assert "2026-12-31" not in page.split('<details class="frontmatter"', 1)[0]


def _git_state(path):
    import subprocess

    def git(*args):
        return subprocess.run(
            ["git", *args],
            cwd=str(path),
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    return (
        git("rev-parse", "HEAD"),
        git("status", "--porcelain"),
        git("for-each-ref", "--format=%(refname) %(objectname)"),
    )


def _compile_page(client, library_id, data=None):
    if data is None:
        return post(client, f"/page/libraries/{library_id}/compile")
    return post(client, f"/page/libraries/{library_id}/compile", data=data)


def _compile_api(client, library_id, body):
    return client.post(f"/v1/libraries/{library_id}/wiki/generate", json=body)


@pytest.mark.parametrize(
    ("page_data", "api_body", "page_range", "api_scope"),
    [
        pytest.param(None, {}, "范围：增量", "incremental", id="missing-scope"),
        pytest.param(
            {"scope": "incremental"},
            {"scope": "incremental"},
            "范围：增量",
            "incremental",
            id="explicit-incremental",
        ),
        pytest.param(
            {"scope": "all"},
            {"scope": "all"},
            "范围：全量",
            "all",
            id="explicit-all",
        ),
    ],
)
def test_compile_scope_agrees_on_the_page_and_the_api(
    tmp_path, monkeypatch, page_data, api_body, page_range, api_scope
):
    model = CompileModel({})
    with make_client(tmp_path, monkeypatch, model=model) as client:
        page_id = client.post("/v1/libraries", json={"name": "page"}).json()["id"]
        page = _compile_page(client, page_id, page_data)
        assert page.status_code == 200, page.text
        assert page_range in page.text
        assert model.labels == []

        api_id = client.post("/v1/libraries", json={"name": "api"}).json()["id"]
        api = _compile_api(client, api_id, api_body)
        assert api.status_code == 200, api.text
        assert api.json()["scope"] == api_scope
        assert model.labels == []


@pytest.mark.parametrize(
    "bad_scope",
    [
        pytest.param("", id="empty"),
        pytest.param("   ", id="whitespace"),
        pytest.param("partial", id="illegal"),
    ],
)
@pytest.mark.parametrize("entry", ["page", "api"])
def test_bad_scope_is_refused_before_compile_starts(tmp_path, monkeypatch, entry, bad_scope):
    model = CompileModel({})
    with make_client(tmp_path, monkeypatch, model=model) as client:
        library_id = client.post("/v1/libraries", json={"name": "handbook"}).json()["id"]
        upload(client, library_id, "leave.md", LEAVE)
        library = client.app.state.libraries.get(library_id)
        before = _git_state(library.path)
        assert before[1] == "", before

        try:
            if entry == "page":
                response = post(
                    client,
                    f"/page/libraries/{library_id}/compile",
                    data={"scope": bad_scope},
                )
            else:
                response = _compile_api(client, library_id, {"scope": bad_scope})
        finally:
            assert model.labels == [], f"scope check let the model run: {model.labels}"

        assert response.status_code == 422, response.text
        assert _git_state(library.path) == before


def test_linked_page_and_api_share_one_pending_batch(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_wiki_generate import SLUG, StubNetwork, plan_reply, source_ids

    from lore_library.wiki_candidates import WikiCandidates

    model = CompileModel({})
    with make_client(tmp_path, monkeypatch, model=model) as client:
        library_id = client.post("/v1/libraries", json={"name": "attendance"}).json()["id"]
        paths = [upload(client, library_id, "attendance.md", ATTENDANCE)]
        model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": write_reply(paths)}
        stub = StubNetwork(source_ids(client, library_id).values(), members=["a", "b"])
        stub.list_networks = lambda: [{"id": n, "name": n} for n in stub.members]
        stub.wiki_vote_progress = lambda *args, **kwargs: {
            "status": "pending",
            "selected_at": dict.fromkeys(stub.members, "now"),
            "waiting": stub.members,
            "approved": [],
            "reason": None,
            "rejected_by": None,
        }
        client.app.state.network = SimpleNamespace(service=stub)
        library = client.app.state.libraries.get(library_id)
        page = _compile_page(client, library_id).text
        batch = WikiCandidates(runtime_dir(tmp_path), library).pending()
        assert batch and batch["change_id"] in page
        assert "待审" in page and SLUG in page and "写了 1 篇" not in page
        report = _compile_api(client, library_id, {"scope": "all"}).json()
        assert not report["published"] and report["change_id"] == batch["change_id"]
        assert not library.articles()
