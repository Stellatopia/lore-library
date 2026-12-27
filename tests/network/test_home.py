"""The home dialog and its single search entry (issue #360).

Real isolated PostgreSQL for the knowledge-network scenarios (a temporary database and
least-privilege login per test) and real ``files`` storage in temporary directories. QMD,
LightRAG and the model are local stand-ins; no real service, model or production data is used.

The dialog selects one or two personal libraries (``@``), one knowledge network (``#``) or the same
by a natural-language name. It shows the selected scope, puts the question on the right and the
answer on the left, asks the user to choose when the scope is unclear or duplicated, refuses a mix
of library and network or several networks, and never falls back to every library.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import secrets
from contextlib import contextmanager
from datetime import date
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_rebuild import TEST_KEY, FakeLightRAG

from lore_library import files_api, files_ask, network_migrate
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.files_index import collection_names
from lore_library.knowledge.llm import ModelResponse
from lore_library.network.lightrag import LightRAGClient
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkService
from lore_library.page import home_scope, routes, views

COLLECTION = "/v1/libraries"
SAME = {"Sec-Fetch-Site": "same-origin"}
OCTET = {"Content-Type": "application/octet-stream"}
ARTICLE = "wiki/references/annual-leave.md"
SAMPLE_DATE = date(2026, 12, 20)


# -- temporary PostgreSQL ---------------------------------------------------------------


class TemporaryDatabase:
    def __init__(self, admin, admin_dsn, runtime_dsn, name, role):
        self.admin = admin
        self.admin_dsn = admin_dsn
        self.runtime_dsn = runtime_dsn
        self.name = name
        self.role = role

    def migrate(self):
        return network_migrate.apply(self.admin_dsn)


@pytest.fixture
def network_db(admin, admin_url):
    port = int(conninfo_to_dict(admin_url).get("port", 5432))
    name = f"lore_home_{uuid4().hex}"
    role = f"home_{uuid4().hex}"
    password = secrets.token_urlsafe(32)
    created_database = created_role = False
    try:
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                "CONNECTION LIMIT 5 PASSWORD {}"
            ).format(sql.Identifier(role), sql.Literal(password))
        )
        created_role = True
        admin.execute(
            sql.SQL(
                "CREATE DATABASE {} OWNER postgres ENCODING 'UTF8' TEMPLATE template0 "
                "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'"
            ).format(sql.Identifier(name))
        )
        created_database = True
        admin_dsn = make_conninfo(admin_url, dbname=name)
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(name), sql.Identifier(role)
                )
            )
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
            conn.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE "
                    "ON TABLES TO {}"
                ).format(sql.Identifier(role))
            )
            conn.execute(sql.SQL("ALTER ROLE {} SET search_path = public").format(sql.Identifier(role)))
        runtime_dsn = f"postgresql://{role}:{quote(password)}@127.0.0.1:{port}/{name}"
        yield TemporaryDatabase(admin, admin_dsn, runtime_dsn, name, role)
    finally:
        if created_database:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        if created_role:
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
        remaining = (
            admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            or admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        )
        assert remaining is None, "temporary database or role was not removed"


# -- local stand-ins --------------------------------------------------------------------


class ScriptedQmd:
    """QMD of the test: registered collections, updates and results by (collection, query)."""

    def __init__(self):
        self.registered = {}
        self.results = {}
        self.searches = []

    def __call__(self, *args):
        if args[:2] == ("collection", "show"):
            if args[2] in self.registered:
                return 0, f"collection {args[2]}\n  Path: {self.registered[args[2]]}\n"
            return 1, "no such collection"
        if args[:2] == ("collection", "add"):
            self.registered[args[4]] = args[2]
            return 0, ""
        if args[:2] == ("collection", "remove"):
            self.registered.pop(args[2], None)
            return 0, ""
        if args[0] == "update":
            return 0, ""
        if args[0] == "search":
            assert args[7] == "--"
            collection, query, top_k = args[2], args[8], int(args[4])
            self.searches.append((collection, query, top_k))
            return 0, json.dumps(self.results.get((collection, query), [])[:top_k])
        return 0, ""


class ScriptedModel:
    def __init__(self, replies=()):
        self.replies = list(replies)
        self.requests = []

    def complete(self, request):
        assert self.replies, "the model was called without a scripted reply"
        self.requests.append(request)
        text = self.replies.pop(0)
        return ModelResponse(
            text=text,
            usage={"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 0, "cached_tokens": None},
            record={
                "label": request.label,
                "outcome": "ok",
                "request": {"system": request.system, "prompt": request.prompt},
            },
        )


class RecordingClient:
    """Wraps the LightRAG client of the built index and records every query."""

    def __init__(self, client):
        self.client = client
        self.queries = []

    def query_data(self, query, **kwargs):
        self.queries.append((query, kwargs))
        return self.client.query_data(query, **kwargs)


def answer_json(status, answer, missing=None):
    return json.dumps({"status": status, "answer": answer, "missing": missing}, ensure_ascii=False)


def replay(collection, filename, line, start, count, *, body="正文"):
    return {
        "file": f"qmd://{collection}/{filename}",
        "line": line,
        "score": 0,
        "title": "qmd title",
        "snippet": f"@@ -{start},{count} @@ (0 before, 0 after)\n{body}",
    }


@contextmanager
def home_world(tmp_path, monkeypatch, *, qmd, model):
    monkeypatch.delenv("LORE_LIBRARY_ASK_ARTICLES", raising=False)
    monkeypatch.delenv("LORE_LIBRARY_ASK_EVIDENCE_CHARS", raising=False)
    monkeypatch.setattr(files_api, "today", lambda: SAMPLE_DATE)
    monkeypatch.setattr(files_ask, "today", lambda: SAMPLE_DATE)
    root = tmp_path / "libraries"
    root.mkdir()
    with TestClient(
        create_app(
            storage=FILES,
            library_root=root,
            runtime_dir=tmp_path / "runtime",
            qmd=qmd,
            model=model,
        ),
        base_url="http://127.0.0.1",
    ) as client:
        yield client


@pytest.fixture
def env(tmp_path, monkeypatch):
    qmd = ScriptedQmd()
    model = ScriptedModel()
    with home_world(tmp_path, monkeypatch, qmd=qmd, model=model) as client:
        yield {"client": client, "qmd": qmd, "model": model, "tmp_path": tmp_path}


# -- helpers ----------------------------------------------------------------------------


def post(client, path, data=None, **kwargs):
    headers = {**SAME, **kwargs.pop("headers", {})}
    return client.post(path, data=data or {}, headers=headers, **kwargs)


def ask_home(client, message):
    return post(client, "/page/ask", data={"message": message})


def create_library(client, name, title):
    made = client.post(COLLECTION, json={"name": name, "title": title})
    assert made.status_code == 201, made.text
    record = made.json()
    return record["id"], client.app.state.libraries.get(record["id"])


def upload(client, library_id, filename, text):
    response = client.post(
        f"{COLLECTION}/{library_id}/sources",
        params={"filename": filename},
        content=text.encode("utf-8"),
        headers=OCTET,
    )
    assert response.status_code == 201, response.text
    return response.json()["path"]


def article_for(path, title, quote):
    return (
        "---\n"
        f'title: "{title}"\n'
        'category: "reference"\n'
        f'sources: ["{path}"]\n'
        'updated: "2026-12-20"\n'
        "---\n"
        "\n"
        f"# {title}\n"
        "\n"
        f"{quote}[^k1]\n"
        "\n"
        f'[^k1]: "{quote}" — [原文](<{path}#L1>)\n'
    )


def add_dossier(client, qmd, name, title, quote, *, filename="leave.md", query="年假"):
    library_id, library = create_library(client, name, title)
    path = upload(client, library_id, filename, quote + "\n")
    library.apply({ARTICLE: article_for(path, title, quote).encode("utf-8")}, "compile", "fixture")
    wiki_id = str(library.config().get("wiki_id"))
    collection, _raw = collection_names(wiki_id)
    qmd.results[(collection, query)] = [
        replay(collection, "references/annual-leave.md", 11, 11, 1, body=quote)
    ]
    return {
        "id": library_id,
        "library": library,
        "wiki_id": wiki_id,
        "collection": collection,
        "path": path,
    }


def searches_of(qmd):
    """The distinct library collections searched, in order (a query may be tried then split)."""
    return list(dict.fromkeys(entry[0] for entry in qmd.searches))


def run_record(client, page):
    match = re.search(r"处理记录：([0-9a-fA-F-]{36})", page)
    assert match, "the page did not show its processing record"
    path = client.app.state.settings.runtime_dir / "runs" / f"ask-{match.group(1)}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def reference_links(page):
    return [
        html_lib.unescape(href) for href in re.findall(r'href="(/page/libraries/[^"]*/view\?[^"]*)"', page)
    ]


def build_network(client, database, fake, library_ids, name="synthetic-net"):
    service = NetworkService(database.runtime_dsn, client.app.state.libraries)
    network = service.create_network(name)
    for library_id in library_ids:
        service.select_library(network["id"], library_id)
    client_for_lightrag = LightRAGClient(
        fake.url, api_key=TEST_KEY, timeout=5, poll_timeout=10, poll_interval=0.01
    )
    index = NetworkIndexService(database.runtime_dsn, client.app.state.libraries, client_for_lightrag)
    report = index.rebuild(network["id"])
    assert report["status"] == "succeeded", report
    recorder = RecordingClient(client_for_lightrag)
    index.lightrag = recorder
    client.app.state.network = NetworkRuntime(service, index)
    return service, index, network, recorder


# -- @, natural language and the chooser on personal libraries ---------------------------


def test_home_selects_one_library_by_at_or_name_and_chooses_on_duplicates(env):
    client, qmd, model = env["client"], env["qmd"], env["model"]
    a = add_dossier(client, qmd, "attendance", "考勤和休假", "全职员工每年享有十天年假，按入职日期折算。")
    b = add_dossier(client, qmd, "overtime", "加班", "兼职员工每年享有五天年假，按入职日期折算。")
    c = add_dossier(client, qmd, "finance", "财务", "财务报销每天截止到下午五点。")
    d = add_dossier(client, qmd, "finance-2", "财务", "财务报销需要部门负责人签字。")
    e = add_dossier(client, qmd, "leave-space", "连续 假期", "连续休假每年额外有三天年假。")

    # @library: one selected scope, the question on the right and the answer on the left.
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    response = ask_home(client, "@考勤和休假 年假有几天？")
    page = response.text
    assert response.status_code == 200, page
    assert "已选范围：个人库 考勤和休假" in page
    assert '<div class="chat-question">' in page and '<div class="chat-answer">' in page
    assert "问题：年假有几天？" in page
    assert "有原文依据" in page and "全职员工每年享有十天年假。" in page
    assert re.search(r'class="reference"', page) and "全职员工每年享有十天年假，按入职日期折算。" in page
    assert "兼职员工" not in page and "财务报销" not in page
    assert searches_of(qmd) == [a["collection"]]
    recording = run_record(client, page)
    assert recording["question"] == "年假有几天？"
    assert [entry["library_id"] for entry in recording["retrieval"]["libraries"]] == [a["wiki_id"]]
    prompt = model.requests[-1].prompt
    assert "十天年假" in prompt and "五天年假" not in prompt and "财务报销" not in prompt
    single_search_count = len(qmd.searches)

    # The reference links back to the selected library's original source lines.
    links = reference_links(page)
    assert len(links) == 1
    parts = urlsplit(links[0])
    assert parts.path == f"/page/libraries/{a['id']}/view"
    query = parse_qs(parts.query)
    assert query["path"] == [a["path"]]
    assert query["start"] == ["1"] and query["end"] == ["1"]
    assert parts.fragment.startswith("L")
    source_page = client.get(links[0])
    assert source_page.status_code == 200, source_page.text
    assert "全职员工每年享有十天年假，按入职日期折算。" in source_page.text
    assert 'class="source-line highlight"' in source_page.text

    # Quoted names with spaces, Chinese punctuation after a mention, and @ inside a question.
    qmd.searches.clear()
    model.replies = [answer_json("answered", "连续休假每年额外有三天年假。[E1]")]
    quoted = ask_home(client, '@"连续 假期" 年假有几天？')
    assert quoted.status_code == 200, quoted.text
    assert "已选范围：个人库 连续 假期" in quoted.text
    assert "问题：年假有几天？" in quoted.text
    assert searches_of(qmd) == [e["collection"]]

    qmd.searches.clear()
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    punct = ask_home(client, "@考勤和休假，年假有几天？")
    assert punct.status_code == 200, punct.text
    assert "已选范围：个人库 考勤和休假" in punct.text
    assert "问题：年假有几天？" in punct.text

    # Two aliases of the same library are one scope: deduplicated by library id.
    qmd.searches.clear()
    model.requests.clear()
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    aliases = ask_home(client, "@attendance @考勤和休假 年假有几天？")
    assert aliases.status_code == 200, aliases.text
    assert "已选范围：个人库 考勤和休假<" in aliases.text
    assert "考勤和休假、考勤和休假" not in aliases.text
    assert len(qmd.searches) == single_search_count
    recording = run_record(client, aliases.text)
    assert [entry["library_id"] for entry in recording["retrieval"]["libraries"]] == [a["wiki_id"]]

    qmd.searches.clear()
    model.requests.clear()
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    email = ask_home(client, "@考勤和休假 联系 a@example.com 年假有几天？")
    assert email.status_code == 200, email.text
    assert "已选范围：个人库 考勤和休假" in email.text
    assert "联系 a@example.com 年假有几天？" in email.text
    assert searches_of(qmd) == [a["collection"]]
    assert "联系 a@example.com" in model.requests[-1].prompt

    qmd.searches.clear()
    model.requests.clear()
    no_scope = ask_home(client, "联系 a@example.com 年假有几天？")
    assert no_scope.status_code == 200, no_scope.text
    assert "没有认出要查的范围" in no_scope.text
    assert "没有找到个人库" not in no_scope.text
    assert qmd.searches == [] and model.requests == []

    # Natural-language name selects the same single library; only it is searched.
    qmd.searches.clear()
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    natural = ask_home(client, "在考勤和休假里问 年假有几天？")
    assert natural.status_code == 200, natural.text
    assert "已选范围：个人库 考勤和休假" in natural.text
    assert searches_of(qmd) == [a["collection"]]
    assert run_record(client, natural.text)["question"] == "在考勤和休假里问 年假有几天？"

    # A vague question has no scope: every candidate is offered, nothing is searched or called.
    qmd.searches.clear()
    model.requests.clear()
    vague = ask_home(client, "年假有几天？")
    page = vague.text
    assert vague.status_code == 200, page
    assert "没有认出要查的范围" in page
    assert '<div class="chat-answer">' not in page
    assert 'name="question" value="年假有几天？"' in page
    offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', page)
    assert set(offered) == {
        f"library:{a['id']}",
        f"library:{b['id']}",
        f"library:{c['id']}",
        f"library:{d['id']}",
        f"library:{e['id']}",
    }
    assert qmd.searches == [] and model.requests == []

    # Choosing from the list runs exactly the chosen library.
    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    chosen = post(client, "/page/ask", data={"scope": f"library:{a['id']}", "question": "年假有几天？"})
    assert chosen.status_code == 200, chosen.text
    assert "已选范围：个人库 考勤和休假" in chosen.text
    assert searches_of(qmd) == [a["collection"]]
    assert len(model.requests) == 1

    # Duplicate titles: both the @ form and the natural-language name ask the user to choose.
    qmd.searches.clear()
    model.requests.clear()
    for message in ("@财务 年假有几天？", "财务 年假有几天？"):
        duplicate = ask_home(client, message)
        page = duplicate.text
        assert duplicate.status_code == 200, page
        assert "有多个范围叫这个名字" in page or "有重名或叫法一样的范围" in page
        offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', page)
        assert f"library:{c['id']}" in offered and f"library:{d['id']}" in offered
        assert f"library:{a['id']}" not in offered
        assert '<div class="chat-answer">' not in page
    assert qmd.searches == [] and model.requests == []


def test_home_asks_two_libraries_together_and_never_searches_the_third(env):
    client, qmd, model = env["client"], env["qmd"], env["model"]
    a = add_dossier(client, qmd, "attendance", "考勤和休假", "全职员工每年享有十天年假，按入职日期折算。")
    b = add_dossier(client, qmd, "overtime", "加班", "兼职员工每年享有五天年假，按入职日期折算。")
    c = add_dossier(client, qmd, "finance", "财务", "财务报销每天截止到下午五点。")

    model.replies = [answer_json("answered", "全职十天，兼职五天。[E1][E2]")]
    response = ask_home(client, "@考勤和休假 @加班 年假有几天？")
    page = response.text
    assert response.status_code == 200, page
    assert "已选范围：个人库 考勤和休假、加班" in page
    assert "问题：年假有几天？" in page
    assert "全职十天，兼职五天。" in page
    assert searches_of(qmd) == [a["collection"], b["collection"]]
    assert c["collection"] not in searches_of(qmd)
    recording = run_record(client, page)
    assert [entry["library_id"] for entry in recording["retrieval"]["libraries"]] == [
        a["wiki_id"],
        b["wiki_id"],
    ]
    assert [ref["library_id"] for ref in recording["references"]] == [a["id"], b["id"]]
    assert [ref["text"] for ref in recording["references"]] == [
        "全职员工每年享有十天年假，按入职日期折算。",
        "兼职员工每年享有五天年假，按入职日期折算。",
    ]
    prompt = model.requests[-1].prompt
    assert "[E1] 库：attendance（考勤和休假）" in prompt
    assert "[E2] 库：overtime（加班）" in prompt
    assert "财务报销" not in prompt and c["id"] not in prompt
    # Both references link to their own library, never to the unselected third one.
    links = reference_links(page)
    assert len(links) == 2
    assert {urlsplit(link).path for link in links} == {
        f"/page/libraries/{a['id']}/view",
        f"/page/libraries/{b['id']}/view",
    }

    # Natural language also names both libraries, and still never searches the third.
    qmd.searches.clear()
    model.replies = [answer_json("answered", "全职十天，兼职五天。[E1][E2]")]
    natural = ask_home(client, "考勤和休假和加班 年假有几天？")
    assert natural.status_code == 200, natural.text
    assert "已选范围：个人库 考勤和休假、加班" in natural.text
    assert searches_of(qmd) == [a["collection"], b["collection"]]
    assert c["collection"] not in searches_of(qmd)
    recording = run_record(client, natural.text)
    assert [entry["library_id"] for entry in recording["retrieval"]["libraries"]] == [
        a["wiki_id"],
        b["wiki_id"],
    ]

    # Three personal libraries are refused before any search or model call (explicit and named).
    qmd.searches.clear()
    model.requests.clear()
    natural_many = ask_home(client, "考勤和休假和加班和财务 年假有几天？")
    assert natural_many.status_code == 422, natural_many.text
    assert "scope-too-many-libraries" in natural_many.text
    too_many = ask_home(client, "@考勤和休假 @加班 @财务 年假有几天？")
    assert too_many.status_code == 422, too_many.text
    assert "scope-too-many-libraries" in too_many.text
    assert qmd.searches == [] and model.requests == []


def test_home_without_valid_evidence_does_not_call_the_model(env):
    client, qmd, model = env["client"], env["qmd"], env["model"]
    add_dossier(client, qmd, "attendance", "考勤和休假", "全职员工每年享有十天年假，按入职日期折算。")
    qmd.searches.clear()

    response = ask_home(client, "@考勤和休假 并不存在的问题")
    page = response.text
    assert response.status_code == 200, page
    assert "已选范围：个人库 考勤和休假" in page
    assert "库里的材料不足以回答这个问题" in page or "insufficient_evidence" in page
    assert model.requests == []
    recording = run_record(client, page)
    assert recording["model_calls"] == 0
    assert recording["references"] == []


def test_home_offers_only_active_libraries_and_refuses_an_archived_choice(env):
    client, qmd, model = env["client"], env["qmd"], env["model"]
    keep = add_dossier(client, qmd, "attendance", "考勤和休假", "全职员工每年享有十天年假。")
    gone = add_dossier(client, qmd, "archived", "已归档库", "旧规定每年享有三天年假。")
    record = client.get(f"/v1/libraries/{gone['id']}").json()
    archived = client.post(
        f"/v1/libraries/{gone['id']}/archive",
        headers={"If-Match": f'"{record["revision"]}"'},
    )
    assert archived.status_code == 200, archived.text

    chooser = ask_home(client, "年假有几天？")
    assert chooser.status_code == 200, chooser.text
    offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', chooser.text)
    assert offered == [f"library:{keep['id']}"]

    stale = post(client, "/page/ask", data={"scope": f"library:{gone['id']}", "question": "年假有几天？"})
    assert stale.status_code == 422, stale.text
    assert "scope-invalid" in stale.text
    assert qmd.searches == [] and model.requests == []


def test_home_longer_library_name_wins_over_a_shorter_contained_name(env):
    client, qmd, model = env["client"], env["qmd"], env["model"]
    long = add_dossier(client, qmd, "long", "考勤和休假", "全职员工每年享有十天年假。")
    short = add_dossier(client, qmd, "short", "考勤", "考勤打卡每天上午九点。")

    model.replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    response = ask_home(client, "考勤和休假 年假有几天？")
    assert response.status_code == 200, response.text
    assert "已选范围：个人库 考勤和休假" in response.text
    assert searches_of(qmd) == [long["collection"]]
    assert short["collection"] not in searches_of(qmd)
    recording = run_record(client, response.text)
    assert [entry["library_id"] for entry in recording["retrieval"]["libraries"]] == [long["wiki_id"]]


def test_home_keeps_explicit_mentions_at_the_start_of_the_message():
    libs = [{"id": "lib-a", "name": "attendance", "title": "考勤和休假"}]
    nets = [{"id": "net-1", "name": "net-one"}]

    email = home_scope.parse_message("联系 a@example.com 年假有几天？", libs, nets)
    assert email.selected is None and email.candidates
    assert "没有认出要查的范围" in email.message

    issue = home_scope.parse_message("#net-one 看 #123 是什么", libs, nets)
    assert issue.selected is not None and issue.selected.ids == ("net-1",)
    assert issue.question == "看 #123 是什么"

    both = home_scope.parse_message("保 留 body @inside #also", libs, nets)
    assert both.selected is None and both.question == "保 留 body @inside #also"

    spaced = home_scope.parse_message('@"考勤和休假" 年假有几天？', libs, nets)
    assert spaced.selected is not None and spaced.question == "年假有几天？"

    escaped = home_scope.parse_message(
        '@"带\\"引号的库" 问题', [{"id": "x", "name": "x", "title": '带"引号的库'}], []
    )
    assert escaped.selected is not None and escaped.selected.ids == ("x",)

    question_hash = home_scope.parse_message("#net-one 问题里带 @ 和 #", libs, nets)
    assert question_hash.question == "问题里带 @ 和 #"


def test_single_library_answer_links_to_the_routed_library():
    page = views.ask_result_page(
        "route-library",
        "路由库",
        {
            "grounding_status": "grounded",
            "answer": "答案[E1]",
            "question": "问题",
            "references": [
                {
                    "evidence_id": "E1",
                    "library_id": "foreign-library",
                    "path": "raw/articles/leave.md",
                    "title": "来源",
                    "start_line": 1,
                    "end_line": 1,
                    "file_line_start": 1,
                    "text": "原文",
                }
            ],
            "articles": [
                {
                    "library_id": "foreign-library",
                    "path": "wiki/references/a.md",
                    "title": "文章",
                }
            ],
        },
    )
    assert "/page/libraries/route-library/view" in page
    assert "foreign-library" not in page


# -- scope refusals and the chooser with knowledge networks ------------------------------


def test_home_refuses_mixed_or_multiple_network_scopes_and_offers_choices(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    qmd, model = ScriptedQmd(), ScriptedModel()
    with home_world(tmp_path, monkeypatch, qmd=qmd, model=model) as client:
        create_library(client, "attendance", "考勤和休假")
        service = NetworkService(network_db.runtime_dsn, client.app.state.libraries)
        net_one = service.create_network("net-one")
        net_two = service.create_network("net-two")
        same_name = service.create_network("考勤和休假")
        client.app.state.network = NetworkRuntime(service, None)

        mixed = ask_home(client, "@考勤和休假 #net-one 年假有几天？")
        assert mixed.status_code == 422, mixed.text
        assert "scope-mixed" in mixed.text
        assert qmd.searches == [] and model.requests == []

        several = ask_home(client, "#net-one #net-two 年假有几天？")
        assert several.status_code == 422, several.text
        assert "scope-too-many-networks" in several.text
        assert qmd.searches == [] and model.requests == []

        # A library and a network with the same name are a duplicate: ask the user to choose.
        shared = ask_home(client, "考勤和休假 年假有几天？")
        assert shared.status_code == 200, shared.text
        offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', shared.text)
        assert f"network:{same_name['id']}" in offered
        assert any(value.startswith("library:") for value in offered)
        assert "请选择要查的范围" in shared.text
        assert qmd.searches == [] and model.requests == []

        # Different names of a library and a network mentioned together also ask to choose one.
        add_dossier(client, qmd, "overtime", "加班", "兼职员工每年享有五天年假。")
        mixed_natural = ask_home(client, "加班 和 net-one 年假有几天？")
        assert mixed_natural.status_code == 200, mixed_natural.text
        assert "同时提到了个人库和知识网" in mixed_natural.text
        offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', mixed_natural.text)
        assert any(value.startswith("library:") for value in offered)
        assert f"network:{net_one['id']}" in offered
        assert qmd.searches == [] and model.requests == []

        # Unknown names offer the existing scopes of that kind instead of searching everything.
        unknown_library = ask_home(client, "@不存在 年假有几天？")
        assert unknown_library.status_code == 200, unknown_library.text
        assert "没有找到个人库" in unknown_library.text
        offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', unknown_library.text)
        assert offered and all(value.startswith("library:") for value in offered)

        unknown_network = ask_home(client, "#不存在 年假有几天？")
        assert unknown_network.status_code == 200, unknown_network.text
        assert "没有找到知识网" in unknown_network.text
        offered = re.findall(r'<button type="submit" name="scope" value="([^"]+)">', unknown_network.text)
        assert set(offered) == {
            f"network:{net_one['id']}",
            f"network:{net_two['id']}",
            f"network:{same_name['id']}",
        }
        assert qmd.searches == [] and model.requests == []

        # Bad form input and stale choices are refused as pages.
        assert ask_home(client, "@考勤和休假").status_code == 422
        assert ask_home(client, "   ").status_code == 422
        stale = post(client, "/page/ask", data={"scope": "library:not-a-uuid", "question": "年假"})
        assert stale.status_code == 422 and "scope-invalid" in stale.text
        cross = client.post(
            "/page/ask",
            data={"message": "年假"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert cross.status_code == 403
        assert qmd.searches == [] and model.requests == []

        # A network database outage does not break the personal-library home dialog.
        def unavailable(*_arguments, **_options):
            raise psycopg.OperationalError("database is down")

        monkeypatch.setattr(service, "list_networks", unavailable)
        monkeypatch.setattr(service, "get_network", unavailable)
        degraded = ask_home(client, "@考勤和休假 年假有几天？")
        assert degraded.status_code == 200, degraded.text
        assert "已选范围：个人库 考勤和休假" in degraded.text
        assert "状态码：500" not in degraded.text
        home = client.get("/page/libraries", params={"network": net_one["id"]})
        assert home.status_code == 200, home.text


# -- knowledge network from the home dialog ----------------------------------------------


def test_home_selects_one_network_asks_its_index_and_returns_to_the_source(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    qmd, model = ScriptedQmd(), ScriptedModel()
    try:
        with home_world(tmp_path, monkeypatch, qmd=qmd, model=model) as client:
            a_id, a = create_library(client, "synthetic-a", "合成库甲")
            b_id, b = create_library(client, "synthetic-b", "合成库乙")
            c_id, c = create_library(client, "unselected", "未选库")
            upload(client, a_id, "notes.md", "# 同名记录\n\nvelunara7 的合成盘点结果是 12 箱。\n")
            upload(client, b_id, "notes.md", "# 同名记录\n\nbrimselk4 的合成盘点结果是 19 桶。\n")
            upload(client, c_id, "notes.md", "# 未选记录\n\nleakc9 的合成盘点结果是 99 箱。\n")
            service, _index, network, recorder = build_network(
                client, network_db, fake, [a_id, b_id], name="synthetic net"
            )

            model.replies = [answer_json("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")]
            response = ask_home(client, '#"synthetic net" velunara7 的合成盘点结果是什么？')
            page = response.text
            assert response.status_code == 200, page
            assert "已选范围：知识网 synthetic net" in page
            assert "问题：velunara7 的合成盘点结果是什么？" in page
            assert "velunara7 的合成盘点结果是 12 箱。" in page
            assert "有原文依据" in page
            assert "知识网索引：第 1 版" in page
            assert len(recorder.queries) == 1
            assert recorder.queries[0][0] == "velunara7 的合成盘点结果是什么？"
            assert qmd.searches == [], "a network query must not search the personal libraries"
            prompt = model.requests[-1].prompt
            assert "合成库甲" in prompt and "velunara7" in prompt
            assert "brimselk4" not in prompt and "leakc9" not in prompt
            links = reference_links(page)
            assert len(links) == 1
            parts = urlsplit(links[0])
            assert parts.path == f"/page/libraries/{a_id}/view"
            source_page = client.get(links[0])
            assert source_page.status_code == 200, source_page.text
            assert "velunara7 的合成盘点结果是 12 箱。" in source_page.text
            assert 'class="source-line highlight"' in source_page.text

            # The natural-language network name selects the same one network.
            model.replies = [answer_json("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")]
            natural = ask_home(client, "在 synthetic net 里问 velunara7 的合成盘点结果是什么？")
            assert natural.status_code == 200, natural.text
            assert "已选范围：知识网 synthetic net" in natural.text
            assert len(recorder.queries) == 2
            assert qmd.searches == []

            # A # inside the question is question text, not another network mention.
            model.replies = [answer_json("answered", "velunara7 的合成盘点结果是 12 箱。[E1]")]
            issue = ask_home(client, '#"synthetic net" 看 #123：velunara7 的合成盘点结果是什么？')
            assert issue.status_code == 200, issue.text
            assert "已选范围：知识网 synthetic net" in issue.text
            assert "问题：看 #123：velunara7 的合成盘点结果是什么？" in issue.text
            assert len(recorder.queries) == 3
            assert recorder.queries[-1][0] == "看 #123：velunara7 的合成盘点结果是什么？"

            # No valid material means no model call and the fixed insufficient sentence.
            model.requests.clear()
            empty = ask_home(client, '#"synthetic net" zzzunknown 的合成盘点结果是什么？')
            assert empty.status_code == 200, empty.text
            assert "库里的材料不足以回答这个问题" in empty.text
            assert model.requests == []
            assert len(recorder.queries) == 4

            # A document outside the network's build is rejected, never shown as evidence.
            fake.docs["doc-rogue"] = {
                "id": "doc-rogue",
                "file_source": "stellatopia-item-rogue-g99",
                "text": (
                    "[lorelibrary-index] stellatopia-item-rogue-g99\n"
                    "# 未选记录\n\nleakc9 的合成盘点结果是 99 箱。\n"
                ),
                "track_id": None,
                "polls": 0,
            }
            rogue = ask_home(client, '#"synthetic net" leakc9 的合成盘点结果是什么？')
            assert rogue.status_code == 200, rogue.text
            assert "库里的材料不足以回答这个问题" in rogue.text
            assert "99 箱" not in rogue.text and "未选库" not in rogue.text.split("<h2>提问</h2>")[-1]
            assert model.requests == []
            assert service.get_network(network["id"])["name"] == "synthetic net"
    finally:
        fake.close()


def test_home_wires_the_preselected_network_and_pending_query(tmp_path, monkeypatch, network_db):
    assert network_db.migrate() == [
        "0001_network",
        "0002_network_index",
        "0003_network_default_upload",
        "0004_network_source_pending",
        "0005_network_source_joined_via",
        "0006_network_source_approval",
        "0007_network_index_cleanup",
        "0008_network_source_rejection",
        "0009_incremental_submission",
        "0011_reinstated_admission",
        "0013_network_delete_cleanup",
        "0014_network_index_naming_version",
    ]
    fake = FakeLightRAG().start()
    qmd, model = ScriptedQmd(), ScriptedModel()
    try:
        with home_world(tmp_path, monkeypatch, qmd=qmd, model=model) as client:
            a_id, _a = create_library(client, "synthetic-a", "合成库甲")
            upload(client, a_id, "notes.md", "# 同名记录\n\nvelunara7 的合成盘点结果是 12 箱。\n")
            network_name = 'synthetic "net"'
            _service, _index, network, recorder = build_network(
                client, network_db, fake, [a_id], name=network_name
            )

            page = client.get("/page/libraries", params={"network": network["id"], "query": "alpha"})
            assert page.status_code == 200, page.text
            assert "已为检索预选知识网" in page.text and "synthetic" in page.text
            assert "待检索词：alpha" in page.text
            match = re.search(r'id="home-message"[^>]*>([^<]*)</textarea>', page.text)
            assert match, page.text
            prefilled = html_lib.unescape(match.group(1))
            assert prefilled == '#"synthetic \\"net\\"" alpha'
            assert recorder.queries == [], "the pending query must wait for the user to submit"

            submitted = ask_home(client, prefilled)
            assert submitted.status_code == 200, submitted.text
            assert '已选范围：知识网 synthetic "net"' in html_lib.unescape(submitted.text)
            assert "问题：alpha" in submitted.text
            assert len(recorder.queries) == 1 and recorder.queries[0][0] == "alpha"
            assert model.requests == []
    finally:
        fake.close()


# -- scope guard and left/right layout --------------------------------------------------


def test_home_rejects_an_answer_from_outside_the_selected_scope(env, monkeypatch):
    client = env["client"]
    a = add_dossier(client, env["qmd"], "attendance", "考勤和休假", "全职员工每年享有十天年假。")
    good_reference = {
        "evidence_id": "E1",
        "library_id": a["id"],
        "path": a["path"],
        "title": "来源",
        "start_line": 1,
        "end_line": 1,
        "file_line_start": 1,
        "text": "全职员工每年享有十天年假。",
    }
    cases = [
        {**good_reference, "library_id": "some-other-library"},
        {key: value for key, value in good_reference.items() if key != "library_id"},
        "not-a-mapping",
    ]
    for index, reference in enumerate(cases):
        rogue = {
            "grounding_status": "grounded",
            "answer": "外库答案[E1]",
            "question": "年假有几天？",
            "references": [reference],
            "articles": [],
            "evidence": [reference] if index == 0 else [],
            "run_id": str(uuid4()),
        }

        async def fake_ask(request, values, body=rogue):
            assert values["library_ids"] == [a["id"]]
            return body

        monkeypatch.setattr(routes, "ask_libraries_route", fake_ask)
        response = ask_home(client, "@考勤和休假 年假有几天？")
        assert response.status_code == 502, (index, response.text)
        assert "cross-scope-result" in response.text
        assert "外库答案" not in response.text and "外库原文" not in response.text


def test_home_puts_the_question_on_the_right_and_the_answer_on_the_left(env):
    client = env["client"]
    css = client.get("/page/static/page.css").text
    question = re.search(r"\.chat-question\s*\{([^}]*)\}", css)
    answer = re.search(r"\.chat-answer\s*\{([^}]*)\}", css)
    assert question and answer, css
    assert "align-self: flex-end" in question.group(1)
    assert "margin-left: auto" in question.group(1)
    assert "align-self: flex-start" in answer.group(1)
    assert "margin-right: auto" in answer.group(1)
    add_dossier(client, env["qmd"], "attendance", "考勤和休假", "全职员工每年享有十天年假。")
    env["model"].replies = [answer_json("answered", "全职员工每年享有十天年假。[E1]")]
    page = ask_home(client, "@考勤和休假 年假有几天？").text
    chat = re.search(r'<div class="chat">(.*?)</div>\s*</section>', page, re.S)
    assert chat
    assert '<div class="chat-question">' in chat.group(1)
    assert '<div class="chat-answer">' in chat.group(1)
    assert chat.group(1).index('class="chat-question"') < chat.group(1).index('class="chat-answer"')
