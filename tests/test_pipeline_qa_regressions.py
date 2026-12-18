"""Targeted regressions for the independent QA findings in issue #47.

Existing tests remain unchanged. The scripted model acts through the real tool API;
real QMD is required for CLI behavior and retrieval/recovery journeys.
"""

import json
import os
import shlex
import subprocess
import threading
from contextlib import nullcontext
from dataclasses import replace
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

from conftest import assert_problem, files_under, seed_scripted_runtime_assets
from lore_library.knowledge import opencode, qmd
from lore_library.knowledge.runtime import RuntimeSettings
from lore_library.knowledge.service import KnowledgeService, Session
from lore_library.problems import Problem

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
            (rank, row["score"], row["file"].rsplit("/", 1)[-1]) for rank, row in enumerate(expected, 1)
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
    for endpoint, response in (
        ("GET /index", rig.c.get(url + "/index")),
        ("POST /index", rig.c.post(url + "/index")),
        ("POST /search", search(rig, library["id"], "limit")),
        ("POST /ask", rig.c.post(url + "/ask", json={"question": "What is the limit?"})),
    ):
        assert response.status_code == 503, f"{endpoint}: {response.text}"
        assert_problem(response, 503, KIND + "runtime-unavailable")
        assert "PRIVATE-QMD-DETAIL" not in response.text, endpoint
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
    """QA-LL-05: live scoped tool rejects invalid inputs and retains valid/default behavior."""
    library, policy = indexed(rig, fake)
    invalid = [
        {},
        {"query": ""},
        {"query": "   "},
        {"query": 123},
        {"query": "limit", "top_k": "bad"},
        {"query": "limit", "top_k": -5},
        {"query": "limit", "top_k": 0},
        {"query": "limit", "top_k": 21},
        {"query": "limit", "top_k": True},
        {"query": "limit", "top_k": False},
        {"query": "limit", "top_k": 1.5},
        {"query": "limit", "top_k": None},
        {"query": "x" * 501},
        {"query": "limit", "unexpected": True},
    ]
    valid = [
        {"query": "limit"},
        {"query": "limit", "top_k": 1},
        {"query": "limit", "top_k": 20},
    ]
    probes = [{"probe": ["POST", "/search", body]} for body in invalid]
    allowed = [{"call": ["POST", "/search", body]} for body in valid]
    fake.script(
        "ask",
        probes + allowed + read_step(ref(policy, 4)) + answer_step("Limit is 2,500 USD.", ref(policy, 4)),
    )
    assert ask(rig, library["id"], "What is the limit?")["grounding_status"] == "grounded"
    assert [entry["status"] for entry in fake.calls() if entry.get("probe")] == [422] * len(invalid)
    valid_calls = [entry for entry in fake.calls("/search") if not entry.get("probe")]
    assert [entry["status"] for entry in valid_calls] == [200, 200, 200]
    assert all(entry["response"]["hits"] for entry in valid_calls)
    assert len(valid_calls[1]["response"]["hits"]) <= 1


@pytest.mark.parametrize("answer", ["", " \t "])
def test_empty_answer_is_not_grounded(rig, fake, answer):
    """QA-LL-06: a real read and canonical reference do not replace answer text."""
    library, policy = indexed(rig, fake)
    fake.script("ask", read_step(ref(policy, 4)) + answer_step(answer, ref(policy, 4)))
    result = ask(rig, library["id"], "What is the limit?")
    assert result["grounding_status"] == "insufficient_evidence"
    assert result["run_ok"] is True and result["references"] == []
    assert result["answer"].strip()


def _unit_service(tmp_path, monkeypatch):
    """Lightweight KnowledgeService for deterministic unit controls (no DB or external model)."""
    runtime = tmp_path / "runtime"
    seed_scripted_runtime_assets(runtime)
    opencode_bin = tmp_path / "opencode-bin"
    opencode_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    opencode_bin.chmod(0o700)
    qmd_bin = tmp_path / "qmd-bin"
    qmd_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    qmd_bin.chmod(0o700)
    settings = RuntimeSettings(
        runtime_dir=runtime,
        opencode_bin=opencode_bin,
        qmd_bin=qmd_bin,
        model="test-provider/test-model",
        token_command=("echo", "test-key"),
        base_url="http://127.0.0.1:1/v1",
    )

    # The integrated Ask path reads a revision at both ends of a turn. The
    # isolated admission fixture has no state row and must not accept writes.
    def read_revision(query, params):
        assert (
            query.startswith("SELECT ")
            and " FROM public.library_knowledge_state WHERE library_id = %s" in query
        )
        assert len(params) == 1
        return SimpleNamespace(fetchone=lambda: None)

    connection = SimpleNamespace(execute=read_revision)
    repo = SimpleNamespace(transaction=lambda **_kwargs: nullcontext(connection))
    service = KnowledgeService(repo, settings, store=object())
    article_row = {
        "filename": "01-rules.md",
        "title": "Rules",
        "content": "# Rules\nLimit is 2,500 USD.\n",
        "sha256": "a" * 64,
        "citations": 1,
        "unverified": 0,
    }
    monkeypatch.setattr(service, "require_library", lambda _lib, **_kw: None)
    monkeypatch.setattr(service, "articles", lambda _lib: [article_row])
    monkeypatch.setattr(service, "_index_status", lambda _lib, _articles: {"current": True})
    monkeypatch.setattr(
        "lore_library.sources.library_sources",
        lambda _repo, _lib: [{"source_id": "20000000-0000-4000-8000-000000000001"}],
    )
    monkeypatch.setattr("lore_library.sources.require_store", lambda _store: None)
    return service, runtime


@pytest.mark.parametrize("holder", ["generate", "ask"])
def test_preparation_and_admission_serialize_ask_and_generate(tmp_path, monkeypatch, holder):
    """QA-R01: held preparation refuses concurrent Ask/Generate without touching runtime or credentials."""
    service, runtime = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"
    entered = threading.Event()
    release = threading.Event()
    prepare_calls = []
    credential_calls = []
    real_prepare = opencode.prepare

    def blocked_prepare(settings):
        prepare_calls.append(threading.current_thread().name)
        entered.set()
        assert release.wait(timeout=5), "preparation barrier did not release"
        real_prepare(settings)

    monkeypatch.setattr(opencode, "prepare", blocked_prepare)
    monkeypatch.setattr(opencode, "_credential", lambda _settings: credential_calls.append(1) or "k")
    monkeypatch.setattr(
        opencode,
        "run",
        lambda _settings, _session, _prompt, name: {
            "name": name,
            "ok": False,
            "text": "",
            "steps": 0,
            "tool_calls": 0,
            "usage": {"input": 0, "output": 0, "reasoning": 0},
            "cache": {"read": 0, "write": 0},
            "tools": [],
            "finish_reason": "error",
            "error": "stub",
            "duration_s": 0.0,
        },
    )

    result = {}

    def run_holder():
        try:
            if holder == "generate":
                result["value"] = service.generate(library_id)
            else:
                result["value"] = service.ask(library_id, "What is the limit?")
        except BaseException as exc:  # pragma: no cover - surfaced below
            result["error"] = exc

    worker = threading.Thread(target=run_holder, name="holder")
    worker.start()
    try:
        assert entered.wait(timeout=3), f"{holder} did not enter opencode.prepare"
        before_files = files_under(runtime)
        for op_name, call in (
            ("ask", lambda: service.ask(library_id, "What is the limit?")),
            ("generate", lambda: service.generate(library_id)),
        ):
            with pytest.raises(Problem) as exc:
                call()
            assert exc.value.kind == "runtime-busy", f"{holder} vs {op_name}: {exc.value.kind}"
        assert len(prepare_calls) == 1, prepare_calls
        assert credential_calls == []
        assert files_under(runtime) == before_files
    finally:
        release.set()
        worker.join(timeout=5)
    assert "error" not in result, result
    assert not service._run_lock.locked()
    assert service.sessions == {}


def test_busy_generate_does_not_prepare_while_ask_is_running(tmp_path, monkeypatch):
    """QA-R01: refused Generate during an active Ask never prepares runtime files or credentials."""
    service, runtime = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"
    in_run = threading.Event()
    release = threading.Event()
    prepare_calls = []
    credential_calls = []
    real_prepare = opencode.prepare

    def counted_prepare(settings):
        prepare_calls.append(threading.current_thread().name)
        real_prepare(settings)

    def blocked_run(_settings, _session, _prompt, name):
        in_run.set()
        assert release.wait(timeout=5), "run barrier did not release"
        return {
            "name": name,
            "ok": False,
            "text": "",
            "steps": 0,
            "tool_calls": 0,
            "usage": {"input": 0, "output": 0, "reasoning": 0},
            "cache": {"read": 0, "write": 0},
            "tools": [],
            "finish_reason": "error",
            "error": "stub",
            "duration_s": 0.0,
        }

    monkeypatch.setattr(opencode, "prepare", counted_prepare)
    monkeypatch.setattr(opencode, "_credential", lambda _settings: credential_calls.append(1) or "k")
    monkeypatch.setattr(opencode, "run", blocked_run)

    worker = threading.Thread(target=lambda: service.ask(library_id, "What is the limit?"), name="ask-holder")
    worker.start()
    try:
        assert in_run.wait(timeout=3), "ask did not enter opencode.run"
        config_file = runtime / "opencode" / "config" / "opencode" / "opencode.json"
        if config_file.exists():
            config_file.unlink()
        calls_before = len(prepare_calls)
        files_before = files_under(runtime)
        with pytest.raises(Problem) as exc:
            service.generate(library_id)
        assert exc.value.kind == "runtime-busy"
        assert len(prepare_calls) == calls_before
        assert credential_calls == []
        assert files_under(runtime) == files_before
    finally:
        release.set()
        worker.join(timeout=5)
    assert not service._run_lock.locked()


@pytest.mark.parametrize("operation", ["generate", "ask"])
def test_preparation_failure_releases_model_admission(tmp_path, monkeypatch, operation):
    """QA-R01: preparation failure refuses with runtime-unavailable and releases admission."""
    service, _ = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"
    credential_calls = []
    run_calls = []
    prepare_calls = []
    real_prepare = opencode.prepare

    def fail_once(settings):
        prepare_calls.append(1)
        if len(prepare_calls) == 1:
            raise opencode.OpenCodeError("simulated prepare failure")
        real_prepare(settings)

    monkeypatch.setattr(opencode, "prepare", fail_once)
    monkeypatch.setattr(opencode, "_credential", lambda _settings: credential_calls.append(1) or "k")
    monkeypatch.setattr(
        opencode,
        "run",
        lambda _settings, _session, _prompt, name: (
            run_calls.append(name)
            or {
                "name": name,
                "ok": False,
                "text": "",
                "steps": 0,
                "tool_calls": 0,
                "usage": {"input": 0, "output": 0, "reasoning": 0},
                "cache": {"read": 0, "write": 0},
                "tools": [],
                "finish_reason": "error",
                "error": "stub",
                "duration_s": 0.0,
            }
        ),
    )

    invoke = (
        (lambda: service.generate(library_id))
        if operation == "generate"
        else (lambda: service.ask(library_id, "What is the limit?"))
    )
    with pytest.raises(Problem) as exc:
        invoke()
    assert exc.value.kind == "runtime-unavailable"
    assert len(prepare_calls) == 1
    assert credential_calls == []
    assert run_calls == []
    assert not service._run_lock.locked()
    assert service.sessions == {}

    invoke()
    assert len(prepare_calls) == 2
    assert len(run_calls) == 1
    assert not service._run_lock.locked()


def test_ask_tamper_refuses_before_credentials_and_recovers(rigs, fake, qmd_bin):
    """QA-R01: Ask preparation keeps pre-credential tamper refusal and releases admission."""
    rig = rigs("qa-ask-tamper", qmd=qmd_bin)
    library, policy = indexed(rig, fake)
    library_id = library["id"]
    url = rig.url(library_id)
    config_dir = rig.runtime / "opencode" / "config" / "opencode"
    unexpected = config_dir / "AGENTS.md"
    unexpected.write_text("operator-owned instruction\n", encoding="utf-8")
    (config_dir / "opencode.json").unlink()
    rig.marker.unlink(missing_ok=True)
    fake.clear()

    refused = rig.c.post(url + "/ask", json={"question": "What is the limit?"})
    assert_problem(refused, 503, KIND + "runtime-unavailable")
    assert not rig.marker.exists()
    assert not fake.observations()
    assert unexpected.read_text(encoding="utf-8") == "operator-owned instruction\n"

    unexpected.unlink()
    fake.script("ask", read_step(ref(policy, 4)) + answer_step("Limit is 2,500 USD.", ref(policy, 4)))
    recovered = ask(rig, library_id, "What is the limit?")
    assert recovered["grounding_status"] == "grounded"


@pytest.mark.parametrize(
    "case",
    [
        "timeout-status",
        "timeout-build",
        "timeout-search",
        "timeout-ask",
        "timeout-rebuild",
        "malformed-json",
        "malformed-shape",
        "malformed-row",
    ],
)
def test_qmd_adapter_normalizes_timeout_and_malformed_output(tmp_path, monkeypatch, case):
    """QA-R02: deterministic adapter timeout and malformed search output controls."""
    service, _ = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"
    monkeypatch.setattr(service, "_index_status", lambda lib, arts: qmd.status(service.settings, lib, arts))

    def timeout_run(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=["qmd"], timeout=300, stderr="PRIVATE-QMD-TIMEOUT")

    if case == "timeout-status":
        monkeypatch.setattr(qmd.subprocess, "run", timeout_run)
        with pytest.raises(Problem) as exc:
            service.index_status(library_id)
        assert exc.value.kind == "runtime-unavailable"
        assert "PRIVATE-QMD-TIMEOUT" not in str(exc.value)
    elif case == "timeout-build":
        monkeypatch.setattr(qmd.subprocess, "run", timeout_run)
        with pytest.raises(Problem) as exc:
            service.build_index(library_id)
        assert exc.value.kind == "runtime-unavailable"
        assert "PRIVATE-QMD-TIMEOUT" not in str(exc.value)
    elif case == "timeout-ask":
        monkeypatch.setattr(qmd.subprocess, "run", timeout_run)
        with pytest.raises(Problem) as exc:
            service.ask(library_id, "What is the limit?")
        assert exc.value.kind == "runtime-unavailable"
        assert "PRIVATE-QMD-TIMEOUT" not in str(exc.value)
    elif case == "timeout-rebuild":
        monkeypatch.setattr(qmd.subprocess, "run", timeout_run)
        index, error = service._index_state(library_id, rebuild=True)
        assert index is None and error
        assert "PRIVATE-QMD-TIMEOUT" not in error
    else:
        monkeypatch.setattr(service, "_index_status", lambda _lib, _arts: {"current": True})
        if case == "timeout-search":
            monkeypatch.setattr(qmd.subprocess, "run", timeout_run)
        elif case == "malformed-json":
            monkeypatch.setattr(
                qmd.subprocess,
                "run",
                lambda *_a, **_k: SimpleNamespace(
                    returncode=0, stdout="{broken PRIVATE-QMD-STDOUT", stderr=""
                ),
            )
        elif case == "malformed-shape":
            monkeypatch.setattr(
                qmd.subprocess,
                "run",
                lambda *_a, **_k: SimpleNamespace(
                    returncode=0, stdout='{"unexpected": "PRIVATE-QMD-STDOUT"}', stderr=""
                ),
            )
        else:
            monkeypatch.setattr(
                qmd.subprocess,
                "run",
                lambda *_a, **_k: SimpleNamespace(
                    returncode=0, stdout='[{"file": "qmd://lib-x/01-rules.md"}]', stderr=""
                ),
            )
        with pytest.raises(Problem) as exc:
            service.search(library_id, "limit", 5)
        assert exc.value.kind == "runtime-unavailable"
        assert "PRIVATE-QMD-STDOUT" not in str(exc.value)
        assert "PRIVATE-QMD-TIMEOUT" not in str(exc.value)


def test_unrelated_persistence_and_programming_errors_are_not_runtime_unavailable(tmp_path, monkeypatch):
    """QA-R02: persistence failures and programming bugs stay distinct from runtime-unavailable."""
    service, _ = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"

    def fail_persistence(*_args, **_kwargs):
        raise Problem("persistence-unavailable")

    monkeypatch.setattr(service, "articles", fail_persistence)
    for label, call in (
        ("index_status", lambda: service.index_status(library_id)),
        ("build_index", lambda: service.build_index(library_id)),
        ("search", lambda: service.search(library_id, "limit", 5)),
        ("ask", lambda: service.ask(library_id, "What is the limit?")),
    ):
        with pytest.raises(Problem) as exc:
            call()
        assert exc.value.kind == "persistence-unavailable", label

    service2, _ = _unit_service(tmp_path / "prog", monkeypatch)
    monkeypatch.setattr(
        qmd,
        "search",
        lambda *_a, **_k: [
            {
                "rank": 1,
                "score": 0.5,
                "filename": "01-rules.md",
                "start_line": 1,
                "end_line": 2,
                "snippet": "Limit is 2,500 USD.",
            }
        ],
    )

    def bug(*_args, **_kwargs):
        raise TypeError("synthetic programming bug")

    monkeypatch.setattr(service2, "verify_citations", bug)
    with pytest.raises(TypeError, match="synthetic programming bug"):
        service2.search(library_id, "limit", 5)

    monkeypatch.setattr(service2, "articles", bug)
    for _label, call in (
        ("index_status", lambda: service2.index_status(library_id)),
        ("build_index", lambda: service2.build_index(library_id)),
    ):
        with pytest.raises(TypeError, match="synthetic programming bug"):
            call()


def test_real_qmd_current_index_search_failure_and_recovery(rigs, fake, qmd_bin, tmp_path):
    """QA-R02: search failure/malformed output after current status is sanitized and recovers cleanly."""
    mode_file = tmp_path / "qmd-fault-mode"
    wrapper = tmp_path / "qmd-wrapper"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'MODE_FILE="{mode_file}"\n'
        'if [ "$1" = "search" ] && [ -f "$MODE_FILE" ]; then\n'
        '  mode=$(cat "$MODE_FILE")\n'
        '  if [ "$mode" = "exit-fail" ]; then\n'
        '    echo "PRIVATE-SEARCH-STDERR" >&2\n'
        "    exit 2\n"
        "  fi\n"
        '  if [ "$mode" = "bad-json" ]; then\n'
        "    printf '%s\\n' '{broken PRIVATE-SEARCH-STDOUT'\n"
        "    exit 0\n"
        "  fi\n"
        "fi\n"
        f'exec "{qmd_bin}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    rig = rigs("qa-qmd-search-recovery", qmd=str(wrapper))
    library, policy = indexed(rig, fake)
    library_id = library["id"]
    url = rig.url(library_id)

    assert rig.c.get(url + "/index").json()["current"] is True
    baseline = search(rig, library_id, "limit")
    assert baseline.status_code == 200 and baseline.json()["hits"]

    for mode, sentinel in (("exit-fail", "PRIVATE-SEARCH-STDERR"), ("bad-json", "PRIVATE-SEARCH-STDOUT")):
        mode_file.write_text(mode, encoding="utf-8")
        assert rig.c.get(url + "/index").json()["current"] is True, mode
        failed = search(rig, library_id, "limit")
        assert failed.status_code == 503, f"{mode}: {failed.text}"
        assert_problem(failed, 503, KIND + "runtime-unavailable")
        assert sentinel not in failed.text, mode

    mode_file.unlink()
    recovered_search = search(rig, library_id, "limit")
    assert recovered_search.status_code == 200 and recovered_search.json()["hits"]
    fake.script("ask", read_step(ref(policy, 4)) + answer_step("Limit is 2,500 USD.", ref(policy, 4)))
    recovered_ask = ask(rig, library_id, "What is the limit?")
    assert recovered_ask["grounding_status"] == "grounded"


@pytest.mark.parametrize(
    "bad_body",
    [
        "not-a-dict",
        {},
        {"query": ""},
        {"query": "   "},
        {"query": None},
        {"query": 123},
        {"query": "x" * 501},
        {"query": "limit", "top_k": "bad"},
        {"query": "limit", "top_k": -5},
        {"query": "limit", "top_k": 0},
        {"query": "limit", "top_k": 21},
        {"query": "limit", "top_k": True},
        {"query": "limit", "top_k": False},
        {"query": "limit", "top_k": 1.5},
        {"query": "limit", "top_k": None},
        {"query": "limit", "unexpected": True},
    ],
)
def test_tool_search_rejects_invalid_inputs_before_qmd(tmp_path, monkeypatch, bad_body):
    """QA-R03: invalid runtime search payloads are rejected before QMD or search is invoked."""
    service, _ = _unit_service(tmp_path, monkeypatch)
    invoked = []
    monkeypatch.setattr(service, "search", lambda *args: invoked.append(("service", args)))
    monkeypatch.setattr(qmd, "search", lambda *args: invoked.append(("qmd.search", args)))
    monkeypatch.setattr(qmd, "status", lambda *args: invoked.append(("qmd.status", args)))
    session = Session(token="t" * 32, library_id="10000000-0000-4000-8000-000000000001", mode="ask")

    with pytest.raises(Problem) as exc:
        service.tool_search(session, bad_body)
    assert exc.value.kind == "invalid-input"
    assert invoked == []


@pytest.mark.parametrize(
    ("body", "expected_query", "expected_top_k"),
    [
        ({"query": "  limit  "}, "limit", 5),
        ({"query": "limit", "top_k": 1}, "limit", 1),
        ({"query": "limit", "top_k": 20}, "limit", 20),
    ],
)
def test_tool_search_accepts_valid_and_default_inputs(
    tmp_path, monkeypatch, body, expected_query, expected_top_k
):
    """QA-R03: valid and default runtime search inputs reach search with normalized bounds."""
    service, _ = _unit_service(tmp_path, monkeypatch)
    invoked = []
    monkeypatch.setattr(
        service,
        "search",
        lambda library_id, query, top_k: (
            invoked.append((library_id, query, top_k))
            or {"query": query, "engine": "qmd", "mode": "bm25", "hits": []}
        ),
    )
    session = Session(token="t" * 32, library_id="10000000-0000-4000-8000-000000000001", mode="ask")

    response = service.tool_search(session, body)
    assert response["query"] == expected_query
    assert invoked == [(session.library_id, expected_query, expected_top_k)]


def _hit_with_score(score_token, sentinel):
    return (
        '[{"file": "qmd://lib-x/01-rules.md", "score": '
        + score_token
        + ', "line": 1, "snippet": "'
        + sentinel
        + '"}]'
    )


@pytest.mark.parametrize(
    ("label", "score_token", "sentinel"),
    [
        ("nan", "NaN", "PRIVATE-NAN"),
        ("infinity", "Infinity", "PRIVATE-INF"),
        ("neg-infinity", "-Infinity", "PRIVATE-NEGINF"),
        ("overflow-exp", "1e309", "PRIVATE-EXP"),
        ("overflow-int", "9" * 400, "PRIVATE-BIGINT"),
    ],
)
def test_qmd_adapter_rejects_nonfinite_numeric_scores(tmp_path, monkeypatch, label, score_token, sentinel):
    """QA-LL04-R01: nonfinite JSON constants and overflowing scores map to sanitized runtime-unavailable."""
    payload = _hit_with_score(score_token, sentinel)
    service, _ = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"
    monkeypatch.setattr(service, "_index_status", lambda _lib, _arts: {"current": True})
    monkeypatch.setattr(
        qmd.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=payload, stderr=""),
    )
    with pytest.raises(Problem) as exc:
        service.search(library_id, "limit", 5)
    assert exc.value.kind == "runtime-unavailable", label
    assert sentinel not in str(exc.value), label


@pytest.mark.parametrize("endpoint", ["index_status", "search"])
def test_qmd_adapter_translates_invalid_utf8_stdout(tmp_path, monkeypatch, endpoint):
    """QA-LL04-R01: malformed subprocess UTF-8 stdout becomes sanitized runtime-unavailable."""
    service, _ = _unit_service(tmp_path, monkeypatch)
    library_id = "10000000-0000-4000-8000-000000000001"
    bad_qmd = tmp_path / "bad-utf8-qmd"
    bad_qmd.write_text("#!/bin/sh\nprintf '\\377\\376PRIVATE-BAD-UTF8\\n'\nexit 0\n", encoding="utf-8")
    bad_qmd.chmod(0o755)
    monkeypatch.setattr(service, "settings", replace(service.settings, qmd_bin=bad_qmd))
    if endpoint == "index_status":
        monkeypatch.setattr(
            service, "_index_status", lambda lib, arts: qmd.status(service.settings, lib, arts)
        )
        with pytest.raises(Problem) as exc:
            service.index_status(library_id)
    else:
        monkeypatch.setattr(service, "_index_status", lambda _lib, _arts: {"current": True})
        with pytest.raises(Problem) as exc:
            service.search(library_id, "limit", 5)
    assert exc.value.kind == "runtime-unavailable", endpoint
    assert "PRIVATE-BAD-UTF8" not in str(exc.value), endpoint


def test_real_qmd_nonfinite_and_invalid_utf8_search_failure_and_recovery(rigs, fake, qmd_bin, tmp_path):
    """QA-LL04-R01: served real-QMD search sanitizes nonfinite scores and invalid UTF-8, then recovers."""
    mode_file = tmp_path / "qmd-r01-mode"
    wrapper = tmp_path / "qmd-r01-wrapper"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'MODE_FILE="{mode_file}"\n'
        'if [ "$1" = "search" ] && [ -f "$MODE_FILE" ]; then\n'
        '  mode=$(cat "$MODE_FILE")\n'
        '  if [ "$mode" = "nan-score" ]; then\n'
        "    echo " + shlex.quote(_hit_with_score("NaN", "PRIVATE-NAN-SCORE")) + "\n"
        "    exit 0\n"
        "  fi\n"
        '  if [ "$mode" = "overflow-score" ]; then\n'
        "    echo " + shlex.quote(_hit_with_score("1e309", "PRIVATE-OVERFLOW-SCORE")) + "\n"
        "    exit 0\n"
        "  fi\n"
        '  if [ "$mode" = "bad-utf8" ]; then\n'
        "    printf '\\377\\376PRIVATE-RAW-UTF8\\n'\n"
        "    exit 0\n"
        "  fi\n"
        "fi\n"
        f'exec "{qmd_bin}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    rig = rigs("qa-qmd-r01-recovery", qmd=str(wrapper))
    library, _ = indexed(rig, fake)
    library_id = library["id"]
    url = rig.url(library_id)

    assert rig.c.get(url + "/index").json()["current"] is True
    baseline = search(rig, library_id, "limit")
    assert baseline.status_code == 200 and baseline.json()["hits"]

    for mode, sentinel in (
        ("nan-score", "PRIVATE-NAN-SCORE"),
        ("overflow-score", "PRIVATE-OVERFLOW-SCORE"),
        ("bad-utf8", "PRIVATE-RAW-UTF8"),
    ):
        mode_file.write_text(mode, encoding="utf-8")
        assert rig.c.get(url + "/index").json()["current"] is True, mode
        failed = search(rig, library_id, "limit")
        assert failed.status_code == 503, f"{mode}: {failed.text}"
        assert_problem(failed, 503, KIND + "runtime-unavailable")
        assert sentinel not in failed.text, mode

    mode_file.unlink()
    recovered = search(rig, library_id, "limit")
    assert recovered.status_code == 200 and recovered.json()["hits"]
