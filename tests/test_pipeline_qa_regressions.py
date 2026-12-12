"""Targeted regressions for the independent QA findings in issue #47.

Existing tests remain unchanged. The scripted model acts through the real tool API;
real QMD is required for CLI behavior and retrieval/recovery journeys.
"""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from pipeline import (
    KIND,
    answer_step,
    article,
    article_step,
    ask,
    cite,
    generate,
    plan_step,
    prepared,
    read_step,
    ref,
    search,
    topic,
)
from test_f20_index import indexed_library
from test_f22_answers import indexed

from conftest import assert_problem, seed_scripted_runtime_assets
from lore_library.knowledge import qmd
from lore_library.knowledge.runtime import RuntimeSettings

pytestmark = pytest.mark.usefixtures("fresh")


def test_query_is_one_positional_argument(monkeypatch):
    """QA-LL-01: independent argv oracle, even when QMD is unavailable in CI."""
    settings = SimpleNamespace()
    args = []

    def cli(_settings, *argv):
        args.extend(argv)
        return "[]"

    monkeypatch.setattr(qmd, "_qmd", cli)
    assert qmd.search(settings, "synthetic-library", "-25.0", 5) == []
    assert args == ["search", "-c", "lib-synthetic-library", "-n", "5", "--format", "json", "--", "-25.0"]


def test_real_qmd_query_text_preserves_collection_and_native_results(rig, fake, qmd_bin):
    """QA-LL-01: two libraries, literal text, actual native ranks and no extra files."""
    library, _ = indexed_library(rig, fake, terms=("threshold -25.0 degrees",))
    indexed_library(rig, fake, terms=("foreignonly threshold -25.0 degrees",))
    library_id = library["id"]
    home = rig.runtime / "qmd"
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")}
    env.update(
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_DATA_HOME=str(home / "data"),
        QMD_FORCE_CPU="1",
    )
    assert search(rig, library_id, "threshold").status_code == 200
    before = {p.relative_to(home) for p in home.rglob("*") if p.is_file()}
    for query in ("-25.0", "-h", "-n", "--index"):
        native = subprocess.run(
            [qmd_bin, "search", "-c", f"lib-{library_id}", "-n", "5", "--format", "json", "--", query],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        expected = json.loads(native.stdout or "[]")
        assert all(row["file"].startswith(f"qmd://lib-{library_id}/") for row in expected)
        response = search(rig, library_id, query)
        assert response.status_code == 200, response.text
        hits = response.json()["hits"]
        assert [(h["original_rank"], h["score"]["value"], h["document"]["filename"]) for h in hits] == [
            (rank, row["score"], row["file"].rsplit("/", 1)[-1])
            for rank, row in enumerate(expected, 1)
        ]
        assert all("foreignonly" not in h["snippet"] for h in hits)
        assert all(ref["library_id"] == library_id for h in hits for ref in h["source_refs"])
    assert {p.relative_to(home) for p in home.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("fresh_runtime", [False, True])
def test_ask_prepares_without_regenerating_wiki(rigs, fake, qmd_bin, fresh_runtime):
    """QA-LL-02: existing committed Wiki remains unchanged across runtime preparation."""
    rig = rigs("qa-ask-prepare", qmd=qmd_bin)
    library, policy = indexed(rig, fake)
    library_id = library["id"]
    url = rig.url(library_id)
    before = rig.c.get(url + "/wiki").json()
    runtime = rig.runtime
    if fresh_runtime:
        runtime = rig.directory / "new-runtime"
        seed_scripted_runtime_assets(runtime)
        rig.service.env_overrides["LORE_LIBRARY_RUNTIME_DIR"] = str(runtime)
    else:
        (runtime / "opencode" / "config" / "opencode" / "opencode.json").unlink()
        rig.service.env_overrides["LORE_LIBRARY_MODEL_VARIANT"] = "low"
    rig.restart()
    if fresh_runtime:
        assert rig.c.post(url + "/index").json()["current"] is True
    fake.script("ask", read_step(ref(policy, 4)) + answer_step("Limit is 2,500 USD.", ref(policy, 4)))
    result = ask(rig, library_id, "What is the limit?")
    assert result["grounding_status"] == "grounded"
    assert rig.c.get(url + "/wiki").json() == before
    assert (runtime / "opencode" / "config" / "opencode" / "opencode.json").is_file()
    assert (runtime / "opencode" / "plugin" / "index.js").is_file()


def test_empty_real_qmd_index_counts_no_files(rig):
    """QA-LL-03: distinguish a QMD diagnostic line from an actual indexed file."""
    library_id = rig.library()["id"]
    url = rig.url(library_id)
    for response in (rig.c.post(url + "/index"), rig.c.get(url + "/index")):
        assert response.status_code == 200, response.text
        status = response.json()
        assert (status["wiki_articles"], status["files_indexed"], status["current"]) == (0, 0, False)
    assert_problem(search(rig, library_id, "limit"), 409, KIND + "index-missing")


def test_qmd_readiness_requires_executable_file(tmp_path):
    """QA-LL-04: configured path alone is not availability."""
    binary = tmp_path / "qmd"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o644)
    settings = RuntimeSettings(tmp_path, None, binary)
    assert not settings.qmd_ready()
    binary.chmod(0o755)
    assert settings.qmd_ready()


@pytest.mark.parametrize("executable", [False, True])
def test_qmd_failure_is_sanitized_and_does_not_undo_wiki(rigs, fake, tmp_path, executable):
    """QA-LL-04: real process failure, with actual PostgreSQL and no external model."""
    binary = tmp_path / "qmd"
    binary.write_text("#!/bin/sh\necho PRIVATE-QMD-DETAIL >&2\nexit 1\n", encoding="utf-8")
    binary.chmod(0o755 if executable else 0o644)
    rig = rigs("qa-qmd-unavailable", qmd=str(binary))
    library, _ = indexed_without_qmd(rig, fake)
    url = rig.url(library["id"])
    for response in (
        rig.c.get(url + "/index"),
        rig.c.post(url + "/index"),
        search(rig, library["id"], "limit"),
        rig.c.post(url + "/ask", json={"question": "What is the limit?"}),
    ):
        assert_problem(response, 503, KIND + "runtime-unavailable")
        assert "PRIVATE-QMD-DETAIL" not in response.text
    assert rig.c.get(url + "/wiki").json()["items"]


def indexed_without_qmd(rig, fake):
    library, (policy, _) = prepared(rig)
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    report = generate(rig, library["id"])
    assert report["published"] is True and report["status"] == "complete"
    assert report["index_error"]
    return library, policy


def test_runtime_search_rejects_invalid_parameters(rig, fake):
    """QA-LL-05: use live scoped tool calls, not a fabricated status."""
    library, policy = indexed(rig, fake)
    invalid = [
        {"query": "limit", "top_k": "bad"},
        {"query": "limit", "top_k": -5},
        {"query": "limit", "top_k": 21},
        {"query": "limit", "top_k": True},
        {"query": "x" * 501},
        {"query": "limit", "unexpected": True},
    ]
    probes = [{"probe": ["POST", "/search", body]} for body in invalid]
    fake.script(
        "ask",
        probes + read_step(ref(policy, 4)) + answer_step("Limit is 2,500 USD.", ref(policy, 4)),
    )
    assert ask(rig, library["id"], "What is the limit?")["grounding_status"] == "grounded"
    assert [entry["status"] for entry in fake.calls() if entry.get("probe")] == [422] * len(invalid)


@pytest.mark.parametrize("answer", ["", " \t "])
def test_empty_answer_is_not_grounded(rig, fake, answer):
    """QA-LL-06: a real read and canonical reference do not replace answer text."""
    library, policy = indexed(rig, fake)
    fake.script("ask", read_step(ref(policy, 4)) + answer_step(answer, ref(policy, 4)))
    result = ask(rig, library["id"], "What is the limit?")
    assert result["grounding_status"] == "insufficient_evidence"
    assert result["run_ok"] is True and result["references"] == []
    assert result["answer"].strip()
