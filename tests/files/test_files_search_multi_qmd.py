"""Multi-library search against the real QMD (LL-L6b #145): the checks a fake cannot answer.

They run on the Mac when ``LORE_LIBRARY_TEST_QMD_BIN`` names the binary (the ``qmd_bin`` fixture);
anywhere else they are skipped. Every test builds temporary libraries and their QMD directories
below ``tmp_path``.
"""

import json

from files.files_tools import service

SOURCE_A = "全职员工每年享有十天带薪休假，按入职日期折算。\n"
SOURCE_B = "员工每年享有五天带薪休假。\n"


def compiled_library(client, name, title, source_name, source, article_title):
    made = client.post("/v1/libraries", json={"name": name, "title": title})
    assert made.status_code == 201, made.text
    library_id = made.json()["id"]
    uploaded = client.post(
        f"/v1/libraries/{library_id}/sources",
        params={"filename": source_name},
        content=source.encode("utf-8"),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 201, uploaded.text
    path = uploaded.json()["path"]
    article = (
        "---\n"
        f'title: "{article_title}"\n'
        'category: "reference"\n'
        f'sources: ["{path}"]\n'
        'updated: "2026-12-20"\n'
        "---\n"
        "\n"
        f"# {article_title}\n"
        "\n"
        f"{source.strip()}[^k1]\n"
        "\n"
        f'[^k1]: "{source.strip()}" — [原文](<{path}#L1>)\n'
    )
    library = client.app.state.libraries.get(library_id)
    library.apply({"wiki/references/article.md": article.encode("utf-8")}, "compile", article_title)
    return library_id, library


def test_one_qmd_call_over_two_collections_is_capped_and_both_libraries_are_searched(
    tmp_path, monkeypatch, qmd_bin
):
    monkeypatch.setenv("LORE_LIBRARY_QMD_BIN", qmd_bin)
    with service(monkeypatch, tmp_path) as client:
        first_id, first = compiled_library(
            client, "attendance", "考勤和休假", "leave-a.md", SOURCE_A, "年假规定"
        )
        second_id, second = compiled_library(client, "overtime", "加班", "leave-b.md", SOURCE_B, "休假规定")
        first_wiki = str(first.config().get("wiki_id"))
        second_wiki = str(second.config().get("wiki_id"))
        for library_id in (first_id, second_id):
            refreshed = client.post(f"/v1/libraries/{library_id}/index")
            assert refreshed.status_code == 200, refreshed.text

        # One QMD call with one -n 1 over both collections answers one hit, not one per collection.
        call = client.app.state.qmd
        code, out = call(
            "search",
            "带薪休假",
            "-c",
            f"lib-{first_wiki}",
            "-c",
            f"lib-{second_wiki}",
            "-n",
            "1",
            "--format",
            "json",
        )
        assert code == 0, out
        assert len(json.loads(out)) == 1

        answer = client.post(
            "/v1/search",
            json={"query": "带薪休假", "library_ids": [first_id, second_id]},
        )
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["fallback"] is False
        wiki_hits = [hit for hit in body["hits"] if hit["layer"] == "wiki"]
        assert {hit["library_id"] for hit in wiki_hits} == {first_wiki, second_wiki}
        for hit in wiki_hits:
            assert hit["mapping_status"] == "mapped"
            assert len(hit["source_refs"]) == 1
            assert "@@" not in hit["snippet"]
        assert first.git.command(["status", "--porcelain"]).stdout.strip() == b""
        assert second.git.command(["status", "--porcelain"]).stdout.strip() == b""


def test_option_shaped_queries_do_not_change_the_selected_collection(tmp_path, monkeypatch, qmd_bin):
    monkeypatch.setenv("LORE_LIBRARY_QMD_BIN", qmd_bin)
    with service(monkeypatch, tmp_path) as client:
        first, _ = compiled_library(client, "attendance", "考勤", "a.md", SOURCE_A, "年假规定")
        second, _ = compiled_library(client, "overtime", "加班", "b.md", SOURCE_B, "休假规定")
        for library_id in (first, second):
            assert client.post(f"/v1/libraries/{library_id}/index").status_code == 200
        home = client.app.state.qmd_home
        original = {path for path in home.rglob("*") if path.is_file()}
        for query in ("--help", "--version", "--index=qa47probe", "-带薪休假", "五天", "带薪休假"):
            response = client.post(f"/v1/libraries/{first}/search", json={"query": query, "top_k": 1})
            assert response.status_code == 200, query
            body = response.json()
            assert not body["qmd_unavailable"], query
            assert "五天" not in str(body["hits"])
            if query == "五天":
                assert body["hits"] == []
            if query == "带薪休假":
                assert len(body["hits"]) == 1 and "十天" in str(body["hits"])
        assert {path for path in home.rglob("*") if path.is_file()} == original
