"""Multi-library search over the ``files`` storage (LL-L6b #145): every library is searched on its
own, the hits are merged by rank in turn and nothing is cut; the libraries are the ones asked for,
or every active library by name.

No real QMD runs here: one callable answers per command and replays the format of QMD's JSON. The
real QMD is checked by ``test_files_search_multi_qmd.py``.
"""

import json

import jsonschema
import pytest

from files.files_tools import service
from lore_library import frontmatter

MULTI_SEARCH = "/v1/search"
OCTET_STREAM = {"Content-Type": "application/octet-stream"}


class SearchQmd:
    """QMD of the test: registered collections, updates, and results by (collection, query)."""

    def __init__(self):
        self.registered = {}
        self.calls = []
        self.results = {}
        self.searches = []
        self.fail_search = False
        self.available = True

    def __call__(self, *args):
        self.calls.append(args)
        if not self.available:
            return 1, "qmd is not running"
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
            if self.fail_search:
                return 1, "search failed"
            assert args[7] == "--"
            query = args[8]
            collection = args[2]
            top_k = int(args[4])
            self.searches.append((collection, query, top_k))
            value = self.results.get((collection, query), [])
            value = value() if callable(value) else value
            return 0, json.dumps(value[:top_k])
        return 0, ""

    def only(self, verb):
        return [call for call in self.calls if call[0] == verb]


def replay(collection, filename, line, start, count, *, body="正文", score=0, title="qmd title"):
    return {
        "file": f"qmd://{collection}/{filename}",
        "line": line,
        "score": score,
        "title": title,
        "snippet": f"@@ -{start},{count} @@ (0 before, 0 after)\n{body}",
    }


def upload(client, library_id, filename, body):
    answer = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": filename},
        content=body.encode("utf-8"),
        headers=OCTET_STREAM,
    )
    assert answer.status_code == 201, answer.text
    return answer.json()["path"]


def write_article(library, path, text):
    library.apply({path: text.encode("utf-8")}, "compile", f"write {path}")


def article_for(path, title, quote, key="k1"):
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
        f"{quote}[^{key}]\n"
        "\n"
        f'[^{key}]: "{quote}" — [原文](<{path}#L1>)\n'
    )


def make_library(client, name, title):
    made = client.post("/v1/libraries", json={"name": name, "title": title})
    assert made.status_code == 201, made.text
    return made.json()["id"], client.app.state.libraries.get(made.json()["id"])


def offset_of(library, path):
    text = (library.path / path).read_text(encoding="utf-8")
    _, body = frontmatter.split(text)
    return text.count("\n", 0, len(text) - len(body))


def multi_search(client, query="年假", **extra):
    response = client.post(MULTI_SEARCH, json={"query": query, **extra})
    assert response.status_code == 200, response.text
    body = response.json()
    served = client.get("/openapi.json").json()["components"]
    jsonschema.validate(body, {"$ref": "#/components/schemas/SearchResponse", "components": served})
    return body


def run_record(client, run_id):
    path = client.app.state.settings.runtime_dir / "runs" / f"search-{run_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def two_libraries(tmp_path, monkeypatch):
    """A service with two libraries, each holding a source and a Wiki article citing it."""
    fake = SearchQmd()
    with service(monkeypatch, tmp_path, qmd=fake) as client:
        attendance_id, attendance = make_library(client, "attendance", "考勤和休假")
        leave = upload(client, attendance_id, "leave.md", "全职员工每年享有十天年假。\n")
        write_article(
            attendance,
            "wiki/references/annual-leave.md",
            article_for(leave, "年假规定", "全职员工每年享有十天年假。"),
        )
        overtime_id, overtime = make_library(client, "overtime", "加班")
        overtime_path = upload(client, overtime_id, "overtime.md", "年假调休需要部门负责人批准。\n")
        write_article(
            overtime,
            "wiki/references/overtime.md",
            article_for(overtime_path, "加班规定", "年假调休需要部门负责人批准。"),
        )
        yield {
            "client": client,
            "fake": fake,
            "attendance_id": attendance_id,
            "attendance": attendance,
            "overtime_id": overtime_id,
            "overtime": overtime,
            "overtime_path": overtime_path,
        }


# -- the main path -----------------------------------------------------------------------------


def test_two_libraries_are_searched_one_by_one_and_merged_by_rank(two_libraries):
    client = two_libraries["client"]
    fake = two_libraries["fake"]
    attendance_id, attendance = two_libraries["attendance_id"], two_libraries["attendance"]
    overtime_id, overtime = two_libraries["overtime_id"], two_libraries["overtime"]
    write_article(
        attendance,
        "wiki/references/annual-leave-2.md",
        article_for(
            upload(client, attendance_id, "leave2.md", "全职员工每年享有十天年假，按入职日期折算。\n"),
            "年假补充",
            "全职员工每年享有十天年假，按入职日期折算。",
        ),
    )
    write_article(
        overtime,
        "wiki/references/overtime-2.md",
        article_for(
            upload(client, overtime_id, "overtime2.md", "加班需要部门负责人批准，提前申请。\n"),
            "加班补充",
            "加班需要部门负责人批准，提前申请。",
        ),
    )
    attendance_collection = f"lib-{attendance.config().get('wiki_id')}"
    overtime_collection = f"lib-{overtime.config().get('wiki_id')}"
    fake.results[(attendance_collection, "年假")] = [
        replay(attendance_collection, "references/annual-leave.md", 10, 10, 1),
        replay(attendance_collection, "references/annual-leave-2.md", 10, 10, 1),
    ]
    fake.results[(overtime_collection, "年假")] = [
        replay(overtime_collection, "references/overtime.md", 10, 10, 1),
        replay(overtime_collection, "references/overtime-2.md", 10, 10, 1),
    ]

    body = multi_search(client, library_ids=[attendance_id, overtime_id], top_k=2)

    # One QMD search per library, each with its own collection and top_k.
    assert fake.searches == [
        (attendance_collection, "年假", 2),
        (overtime_collection, "年假", 2),
    ]
    # Rank 1 of each library first, then rank 2 of each: nothing is cut to top_k.
    assert [hit["library_id"] for hit in body["hits"]] == [
        str(attendance.config().get("wiki_id")),
        str(overtime.config().get("wiki_id")),
        str(attendance.config().get("wiki_id")),
        str(overtime.config().get("wiki_id")),
    ]
    assert [hit["original_rank"] for hit in body["hits"]] == [1, 1, 2, 2]
    assert [hit["hit_id"] for hit in body["hits"]] == ["qmd:1", "qmd:2", "qmd:3", "qmd:4"]
    assert all(hit["layer"] == "wiki" for hit in body["hits"])
    assert all(hit["mapping_status"] == "mapped" for hit in body["hits"])
    assert body["fallback"] is False
    assert body["queries"] == ["年假"]
    assert body["hits"][0]["library_name"] == "attendance"
    assert body["hits"][0]["library_title"] == "考勤和休假"
    assert body["hits"][1]["library_name"] == "overtime"
    assert body["hits"][1]["library_title"] == "加班"

    record = run_record(client, body["run_id"])
    assert record["kind"] == "search"
    assert record["library_id"] == str(attendance.config().get("wiki_id"))
    assert [entry["library_id"] for entry in record["retrieval"]["libraries"]] == [
        str(attendance.config().get("wiki_id")),
        str(overtime.config().get("wiki_id")),
    ]
    assert record["retrieval"]["libraries"][0]["wiki"] == {
        "queries": ["年假"],
        "hits": 2,
        "verified_refs": 2,
    }
    assert record["retrieval"]["libraries"][1]["wiki"] == {
        "queries": ["年假"],
        "hits": 2,
        "verified_refs": 2,
    }


def test_a_library_without_a_verified_reference_falls_back_to_raw(two_libraries):
    client = two_libraries["client"]
    fake = two_libraries["fake"]
    attendance_id, attendance = two_libraries["attendance_id"], two_libraries["attendance"]
    overtime_id, overtime = two_libraries["overtime_id"], two_libraries["overtime"]
    write_article(
        attendance,
        "wiki/references/annual-leave-2.md",
        article_for(
            upload(client, attendance_id, "leave2.md", "全职员工每年享有十天年假，按入职日期折算。\n"),
            "年假补充",
            "全职员工每年享有十天年假，按入职日期折算。",
        ),
    )
    # The overtime library's Wiki search finds nothing, so it falls back to the raw layer.
    attendance_collection = f"lib-{attendance.config().get('wiki_id')}"
    overtime_wiki = f"lib-{overtime.config().get('wiki_id')}"
    overtime_raw = f"raw-{overtime.config().get('wiki_id')}"
    fake.results[(attendance_collection, "现在的年假有几天？")] = []
    fake.results[(attendance_collection, "年假")] = [
        replay(attendance_collection, "references/annual-leave.md", 10, 10, 1),
        replay(attendance_collection, "references/annual-leave-2.md", 10, 10, 1),
    ]
    fake.results[(overtime_wiki, "现在的年假有几天？")] = []
    fake.results[(overtime_wiki, "年假")] = []
    fake.results[(overtime_raw, "现在的年假有几天？")] = []
    offset = offset_of(overtime, two_libraries["overtime_path"])
    fake.results[(overtime_raw, "年假")] = [
        replay(
            overtime_raw,
            two_libraries["overtime_path"].split("/", 1)[1],
            offset + 1,
            offset + 1,
            1,
        )
    ]

    body = multi_search(client, "现在的年假有几天？", library_ids=[attendance_id, overtime_id], top_k=2)

    assert body["fallback"] is True
    assert body["queries"] == ["现在的年假有几天？", "年假"]
    # Round one: the first hit of each library; round two: the second hit of attendance.
    assert [hit["library_id"] for hit in body["hits"]] == [
        str(attendance.config().get("wiki_id")),
        str(overtime.config().get("wiki_id")),
        str(attendance.config().get("wiki_id")),
    ]
    assert [hit["layer"] for hit in body["hits"]] == ["wiki", "raw", "wiki"]
    assert [hit["original_rank"] for hit in body["hits"]] == [1, 1, 2]
    raw_hit = body["hits"][1]
    assert raw_hit["mapping_status"] == "mapped"
    assert raw_hit["category"] is None and raw_hit["updated"] is None
    assert raw_hit["needs_recompile"] is None
    assert raw_hit["source_count"] == 1
    assert raw_hit["source_refs"][0]["path"] == two_libraries["overtime_path"]
    record = run_record(client, body["run_id"])
    overtime_entry = record["retrieval"]["libraries"][1]
    assert overtime_entry["library_id"] == str(overtime.config().get("wiki_id"))
    assert overtime_entry["raw"]["hits"] == 1


# -- which libraries ---------------------------------------------------------------------------


def test_without_library_ids_every_active_library_is_searched_by_name(two_libraries):
    client = two_libraries["client"]
    fake = two_libraries["fake"]
    attendance = two_libraries["attendance"]
    overtime = two_libraries["overtime"]
    # Made after both, then archived: it must not be searched.
    archived_id, _archived = make_library(client, "archive-me", "归档库")
    revision = client.get(f"/v1/libraries/{archived_id}").headers["etag"].strip('"')
    assert (
        client.post(f"/v1/libraries/{archived_id}/archive", headers={"If-Match": f'"{revision}"'}).status_code
        == 200
    )
    attendance_collection = f"lib-{attendance.config().get('wiki_id')}"
    overtime_collection = f"lib-{overtime.config().get('wiki_id')}"
    fake.results[(attendance_collection, "年假")] = [
        replay(attendance_collection, "references/annual-leave.md", 10, 10, 1)
    ]
    fake.results[(overtime_collection, "年假")] = [
        replay(overtime_collection, "references/overtime.md", 10, 10, 1)
    ]

    body = multi_search(client)

    assert fake.searches == [
        (attendance_collection, "年假", 5),
        (overtime_collection, "年假", 5),
    ]
    assert [hit["library_name"] for hit in body["hits"]] == ["attendance", "overtime"]
    assert archived_id not in {hit["library_id"] for hit in body["hits"]}

    fake.searches.clear()
    given = multi_search(client, library_ids=[two_libraries["overtime_id"], two_libraries["attendance_id"]])
    assert fake.searches == [
        (overtime_collection, "年假", 5),
        (attendance_collection, "年假", 5),
    ]
    assert [hit["library_name"] for hit in given["hits"]] == ["overtime", "attendance"]


# -- what is refused ---------------------------------------------------------------------------


def test_bad_input_and_library_refusals_follow_the_order(two_libraries):
    client = two_libraries["client"]
    fake = two_libraries["fake"]
    attendance_id = two_libraries["attendance_id"]
    archived_id, _archived = make_library(client, "archive-me", "归档库")
    revision = client.get(f"/v1/libraries/{archived_id}").headers["etag"].strip('"')
    client.post(f"/v1/libraries/{archived_id}/archive", headers={"If-Match": f'"{revision}"'})
    nowhere = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"

    for body in (
        {},
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 501},
        {"query": "年假", "top_k": 0},
        {"query": "年假", "top_k": 21},
        {"query": "年假", "unknown": 1},
        {"query": "年假", "library_ids": []},
        {"query": "年假", "library_ids": [attendance_id, attendance_id]},
        {"query": "年假", "library_ids": [f"id-{index}" for index in range(51)]},
        {"query": "年假", "library_ids": "not-a-list"},
        {"query": "年假", "library_ids": [1]},
    ):
        answer = client.post(MULTI_SEARCH, json=body)
        assert answer.status_code == 422, (body, answer.text)
        assert answer.json()["type"].endswith("invalid-input")

    missing = client.post(MULTI_SEARCH, json={"query": "年假", "library_ids": [nowhere]})
    assert missing.status_code == 404
    assert missing.json()["type"].endswith("library-not-found")
    archived = client.post(MULTI_SEARCH, json={"query": "年假", "library_ids": [archived_id]})
    assert archived.status_code == 409
    assert archived.json()["type"].endswith("library-archived")
    # An unknown library is answered before an archived one.
    both = client.post(MULTI_SEARCH, json={"query": "年假", "library_ids": [archived_id, nowhere]})
    assert both.status_code == 404
    assert fake.searches == []


def test_a_qmd_failure_falls_back_with_a_record(two_libraries):
    client = two_libraries["client"]
    fake = two_libraries["fake"]
    fake.fail_search = True
    answer = client.post(
        MULTI_SEARCH,
        json={"query": "年假", "library_ids": [two_libraries["attendance_id"]]},
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["fallback"] is True
    assert body["qmd_unavailable"] is True
    assert body["index_missing"] is False
    assert body["hits"] == []
    record = run_record(client, body["run_id"])
    assert any("search failed" in warning for warning in record["retrieval"]["warnings"])
