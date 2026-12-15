"""Candidate executable baseline and native reuse probes for LL-F38 / LL-F39 / LL-F40.

Source: https://github.com/Stellatopia/lore-library/issues/28#issuecomment-7657874610
Controls covered (KA-01..KA-06):
- Schema contract validation for WikiRef, PersonalQueryResult, MaintenanceChangeSet,
  OperationContext, and NormalizedTurnOutcome (PASS).
- Live native reuse proofs against real PG 16 + real QMD 2.9.0: model-absent direct
  library/source/QMD independence and runtime API 401/403 enforcement (PASS).
- Live Node.js probe on lore_library/knowledge/plugin/index.js demonstrating the current
  fail-open fallback to ASK on unknown/empty modes (meaningful Red).
- Decision-independent F38/F39/F40 behavioral seams (meaningful Red via NotImplementedError).
"""

import json
import os
import pathlib
import shutil
import subprocess
from importlib import import_module

import jsonschema
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "specs" / "contracts" / "personal-knowledge-agent.schema.json"
PLUGIN_PATH = ROOT / "lore_library" / "knowledge" / "plugin" / "index.js"

LIBRARY_A = "10000000-0000-4000-8000-000000000001"
LIBRARY_B = "10000000-0000-4000-8000-000000000002"
SOURCE_1 = "20000000-0000-4000-8000-000000000001"
RUN_1 = "30000000-0000-4000-8000-000000000001"
DIGEST_A = "a" * 64
DIGEST_B = "b" * 64

FORBIDDEN_TOOLS = frozenset(
    {
        "bash",
        "edit",
        "webfetch",
        "external_directory",
        "task",
        "doom_loop",
        "skill",
        "question",
        "read",
        "glob",
        "grep",
        "list",
        "todowrite",
        "todoread",
        "purge_source",
        "delete_source",
    }
)


def _agent(name, *args, **kwargs):
    return getattr(import_module("lore_library.knowledge.agent_contract"), name)(*args, **kwargs)


def _schema_validator():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


# -- Contract schema & live native reuse proofs (PASS) --------------------------


def test_personal_agent_schema_accepts_distinct_refs_and_rejects_leakage():
    """F38/F39/F40 schema validates WikiRef separately from SourceRef and rejects extra/secret fields."""
    validator = _schema_validator()
    wiki_ref = {
        "ref_kind": "wiki_passage",
        "library_id": LIBRARY_A,
        "filename": "01-notes.md",
        "content_sha256": DIGEST_A,
        "knowledge_revision": 2,
        "start_line": 3,
        "end_line": 5,
    }
    source_ref = {
        "library_id": LIBRARY_A,
        "source_id": SOURCE_1,
        "version": 1,
        "filename": "policy.md",
        "start_line": 2,
        "end_line": 3,
        "content_sha256": DIGEST_B,
    }
    validator.validate(wiki_ref)
    validator.validate(
        {
            "schema_version": 1,
            "contract_type": "personal_query_result",
            "mode": "personal_query",
            "question": "What did my personal note say?",
            "answer": "Note states calibration is quarterly.",
            "grounding_status": "personal_wiki_only",
            "source_references": [],
            "wiki_references": [wiki_ref],
            "run_ok": True,
        }
    )
    # WikiRef must never validate inside source_references (no silent promotion).
    assert not validator.is_valid(
        {
            "schema_version": 1,
            "contract_type": "personal_query_result",
            "mode": "personal_query",
            "question": "Q",
            "answer": "A",
            "grounding_status": "source_grounded",
            "source_references": [wiki_ref],
            "wiki_references": [],
            "run_ok": True,
        }
    )
    validator.validate(
        {
            "schema_version": 1,
            "contract_type": "personal_query_result",
            "mode": "personal_query",
            "question": "Compare policy and note",
            "answer": "Policy says 2500 USD; note adds caveat.",
            "grounding_status": "mixed_source_and_personal",
            "source_references": [source_ref],
            "wiki_references": [wiki_ref],
            "run_ok": True,
        }
    )
    validator.validate(
        {
            "schema_version": 1,
            "contract_type": "operation_context",
            "operation_kind": "maintain",
            "library_id": LIBRARY_A,
            "run_id": RUN_1,
            "instruction": "Update 01-notes.md with the latest policy limit.",
            "wiki_revision": 1,
            "allowed_tools": ["list_inputs", "read_input", "read_wiki", "stage_wiki_upsert"],
            "mutation_scope": "selected_articles",
            "active_sources": [
                {"source_id": SOURCE_1, "filename": "policy.md", "version": 1, "line_count": 10}
            ],
            "untrusted_data_framed": True,
        }
    )
    # Extra secret/oracle fields are rejected by closed schema.
    assert not validator.is_valid(
        {
            "schema_version": 1,
            "contract_type": "operation_context",
            "operation_kind": "ask",
            "library_id": LIBRARY_A,
            "run_id": RUN_1,
            "instruction": "What is the limit?",
            "wiki_revision": 1,
            "allowed_tools": ["search", "read_source"],
            "mutation_scope": "read_only",
            "active_sources": [],
            "untrusted_data_framed": True,
            "provider_api_key": "CREDENTIAL-SENTINEL",
        }
    )


def test_direct_library_source_and_qmd_stay_available_without_model_runtime(rigs, qmd_bin):
    """KA-05 / F40 native reuse proof: missing model runtime leaves direct operations usable."""
    rig = rigs("ka-no-model-independence", model=False, qmd=qmd_bin)
    library = rig.library()
    lib_id = library["id"]
    uploaded = rig.upload(lib_id, "notes.md", b"# Note\nLine 2: limit 12\n")

    # Direct source read, resolution, and QMD status remain operational without OpenCode.
    assert rig.c.get(rig.url(lib_id) + f"/sources/{uploaded['id']}/content").status_code == 200
    resolved = rig.resolve(lib_id, source_id=uploaded["id"], start_line=2, end_line=2).json()
    assert resolved["status"] == "resolved" and resolved["text"] == "Line 2: limit 12"
    index = rig.c.get(rig.url(lib_id) + "/index")
    assert index.status_code == 200 and index.json()["engine"] == "qmd"

    # Model-dependent generate refuses cleanly without crashing the service.
    gen = rig.c.post(rig.url(lib_id) + "/wiki/generate")
    assert gen.status_code == 503 and gen.json()["type"] == "urn:lorelibrary:problem:runtime-unavailable"


def test_runtime_tool_api_refuses_untokenized_and_forged_requests(rigs):
    """KA-03 native reuse proof: existing /runtime surface rejects missing/forged Bearer tokens (401)."""
    rig = rigs("ka-runtime-auth", model=True, qmd="")
    for path in ("/runtime/inputs", "/runtime/search"):
        method = "GET" if path.endswith("/inputs") else "POST"
        kwargs = {} if method == "GET" else {"json": {"query": "limit"}}
        no_tok = rig.c.request(method, path, **kwargs)
        bad_tok = rig.c.request(method, path, headers={"authorization": "Bearer forged-token"}, **kwargs)
        assert no_tok.status_code == 401
        assert bad_tok.status_code == 401


def test_personal_agent_contract_does_not_reuse_evaluation_evidence_status():
    """KA-01 guard: answer basis is `grounding_status`; `evidence_status` stays owned by evaluation.

    `evidence_status` (available | unavailable) is the execution-evidence field of AI-F43/F44 on
    Generate/Ask (PR #46/#49). The personal-agent contract must not reuse that name for answer basis.
    """
    validator = _schema_validator()
    result = validator.schema["$defs"]["PersonalQueryResult"]
    assert "grounding_status" in result["properties"]
    assert "evidence_status" not in json.dumps(validator.schema)
    # Agent vocabulary: neither the evaluation values nor Ask's `grounded`.
    assert set(result["properties"]["grounding_status"]["enum"]) == {
        "source_grounded",
        "mixed_source_and_personal",
        "personal_wiki_only",
        "insufficient_evidence",
        "failed",
    }
    # A result carrying the evaluation-owned name instead of the basis field is invalid.
    assert not validator.is_valid(
        {
            "schema_version": 1,
            "contract_type": "personal_query_result",
            "mode": "personal_query",
            "question": "Q",
            "answer": "A",
            "evidence_status": "available",
            "source_references": [],
            "wiki_references": [],
            "run_ok": True,
        }
    )


# -- Live Node.js plugin fail-closed probe (meaningful Red on current main) -----


@pytest.mark.parametrize("bad_mode", ["", "unknown-evil", "admin", "shell"])
def test_opencode_plugin_must_fail_closed_on_unknown_runtime_mode(bad_mode):
    """KA-03 live Node.js probe: plugin/index.js currently falls back to ASK instead of failing closed."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed")
    script = (
        f"import {{ LoreLibraryPlugin }} from {json.dumps(PLUGIN_PATH.resolve().as_uri())};"
        "try { const res = await LoreLibraryPlugin();"
        " console.log(JSON.stringify({ threw: false, tools: Object.keys(res.tool || {}).sort() }));"
        "} catch (e) { console.log(JSON.stringify({ threw: true, message: String(e) })); }"
    )
    env = {"PATH": os.environ.get("PATH", ""), "LORE_RUNTIME_MODE": bad_mode}
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    observed = json.loads(proc.stdout.strip())
    assert observed["threw"] is True or observed["tools"] == [], (
        f"plugin/index.js failed open for mode={bad_mode!r}: exposed tools {observed['tools']}"
    )


# -- F38 / F39 / F40 decision-independent contract seams (meaningful Red) -------


@pytest.mark.parametrize(
    ("mode", "expected_tools"),
    [
        ("generate", frozenset({"list_inputs", "read_input", "write_plan", "write_wiki", "read_wiki"})),
        ("ask", frozenset({"search", "read_source"})),
        ("personal_query", frozenset({"search", "read_source", "list_wiki", "read_wiki"})),
        (
            "maintain",
            frozenset(
                {
                    "list_inputs",
                    "read_input",
                    "list_wiki",
                    "read_wiki",
                    "search",
                    "stage_wiki_upsert",
                    "stage_wiki_delete",
                }
            ),
        ),
    ],
)
def test_mode_capability_allowlist_is_exact_and_excludes_forbidden_tools(mode, expected_tools):
    """KA-03: each valid mode exposes only its exact allowlist and zero forbidden tools."""
    tools = _agent("resolve_mode_tools", mode)
    assert tools == expected_tools
    assert tools.isdisjoint(FORBIDDEN_TOOLS)


@pytest.mark.parametrize("bad_mode", ["", "unknown", "shell", "network", "GENERATE", None])
def test_unknown_mode_fails_closed(bad_mode):
    """KA-03: unknown or empty runtime mode fails closed with ValueError."""
    with pytest.raises(ValueError):
        _agent("resolve_mode_tools", bad_mode)


def test_personal_query_never_promotes_wiki_ref_to_source_grounded():
    """KA-01: uncited personal note yields personal_wiki_only, never source_grounded."""
    wiki_ref = {
        "ref_kind": "wiki_passage",
        "library_id": LIBRARY_A,
        "filename": "01-personal.md",
        "content_sha256": DIGEST_A,
        "knowledge_revision": 1,
        "start_line": 1,
        "end_line": 2,
    }
    outcome = _agent(
        "classify_personal_query_outcome",
        mode="personal_query",
        answer="Personal note says threshold is 12.",
        source_refs=[],
        wiki_refs=[wiki_ref],
        run_ok=True,
    )
    assert outcome["grounding_status"] == "personal_wiki_only"
    assert outcome["source_references"] == []
    assert outcome["wiki_references"] == [wiki_ref]

    # In strict grounded 'ask' mode, WikiRef alone cannot establish grounded status.
    strict = _agent(
        "classify_personal_query_outcome",
        mode="ask",
        answer="Personal note says threshold is 12.",
        source_refs=[],
        wiki_refs=[wiki_ref],
        run_ok=True,
    )
    assert strict["grounding_status"] == "insufficient_evidence"
    assert strict["source_references"] == []


def test_scoped_maintenance_change_set_edits_targets_and_preserves_peer_bytes():
    """KA-02: authorized upsert + delete mutates only targeted articles, preserving untouched bytes."""
    untouched = "# Untouched Peer\n\nExact bytes preserved — no formatting drift.\n"
    existing = {
        "01-rules.md": "# Rules\nOld text.\n",
        "02-obsolete.md": "# Obsolete\nRemove me.\n",
        "03-peer.md": untouched,
    }
    change_set = {
        "schema_version": 1,
        "contract_type": "maintenance_change_set",
        "library_id": LIBRARY_A,
        "expected_knowledge_revision": 3,
        "allowed_scope": {
            "kind": "selected_articles",
            "filenames": ["01-rules.md", "02-obsolete.md"],
        },
        "upserts": {"01-rules.md": "# Rules\nUpdated text.\n"},
        "deletes": ["02-obsolete.md"],
    }
    resulting = _agent(
        "validate_change_set",
        change_set,
        library_id=LIBRARY_A,
        current_articles=existing,
        current_revision=3,
        authorized_scope={"kind": "selected_articles", "filenames": ["01-rules.md", "02-obsolete.md"]},
    )
    assert resulting["01-rules.md"] == "# Rules\nUpdated text.\n"
    assert "02-obsolete.md" not in resulting
    assert resulting["03-peer.md"] == untouched


@pytest.mark.parametrize(
    ("mutation_kind", "override"),
    [
        ("foreign-library", {"library_id": LIBRARY_B}),
        ("stale-revision", {"expected_knowledge_revision": 2}),
        (
            "forged-all-articles",
            {
                "allowed_scope": {"kind": "all_articles"},
                "upserts": {"03-peer.md": "# Unauthorized edit\n"},
            },
        ),
        (
            "forged-expanded-selection",
            {
                "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md", "03-peer.md"]},
                "upserts": {"03-peer.md": "# Unauthorized edit\n"},
            },
        ),
        ("out-of-scope-file", {"upserts": {"03-peer.md": "# Unauthorized edit\n"}}),
        ("traversal-path", {"upserts": {"../outside.md": "# Escape\n"}}),
        ("colon-filename", {"upserts": {"01-bad:name.md": "# Colon breaks unit_id\n"}}),
        ("conflict-upsert-delete", {"upserts": {"01-rules.md": "# X\n"}, "deletes": ["01-rules.md"]}),
        ("oversize-article", {"upserts": {"01-rules.md": "x" * 262145}}),
    ],
)
def test_unauthorized_or_stale_change_set_cannot_commit(mutation_kind, override):
    """KA-02/KA-03: foreign library, stale revision, out-of-scope, path traversal, or oversize fails."""
    existing = {"01-rules.md": "# Rules\n", "03-peer.md": "# Peer\n"}
    base = {
        "schema_version": 1,
        "contract_type": "maintenance_change_set",
        "library_id": LIBRARY_A,
        "expected_knowledge_revision": 3,
        "allowed_scope": {"kind": "selected_articles", "filenames": ["01-rules.md"]},
        "upserts": {"01-rules.md": "# Rules v2\n"},
        "deletes": [],
    }
    base.update(override)
    with pytest.raises(ValueError):
        _agent(
            "validate_change_set",
            base,
            library_id=LIBRARY_A,
            current_articles=existing,
            current_revision=3,
            authorized_scope={"kind": "selected_articles", "filenames": ["01-rules.md"]},
        )


def test_full_regeneration_guard_protects_nonempty_maintained_wiki():
    """KA-06: non-empty maintained Wiki refuses implicit full replacement without explicit scope."""
    _agent("check_full_regeneration_guard", existing_articles={}, replacement_scope=None)
    _agent(
        "check_full_regeneration_guard",
        existing_articles={"01-note.md": "# Personal Note\n"},
        replacement_scope="full_replace",
    )
    with pytest.raises(ValueError):
        _agent(
            "check_full_regeneration_guard",
            existing_articles={"01-note.md": "# Personal Note\n"},
            replacement_scope=None,
        )


def test_operation_context_is_bounded_framed_and_excludes_oracle_or_secrets():
    """KA-04 / F39: context frames untrusted data and excludes oracle sentinels and secrets."""
    context = _agent(
        "build_operation_context",
        instruction="Summarize active policy rules.",
        operation_kind="maintain",
        library_id=LIBRARY_A,
        run_id=RUN_1,
        wiki_revision=2,
        active_sources=[{"source_id": SOURCE_1, "filename": "policy.md", "version": 1, "line_count": 12}],
        mutation_scope="selected_articles",
    )
    _schema_validator().validate(context)
    serialized = json.dumps(context)
    assert context["untrusted_data_framed"] is True
    for forbidden in ("PRIVATE-ORACLE-SENTINEL", "LORE_LIBRARY_LLM_API_KEY", LIBRARY_B):
        assert forbidden not in serialized


def test_replaceable_scripted_adapter_executes_and_always_closes_session():
    """KA-05 / F40: scripted AgentRuntimeAdapter runs through the same seam and closes on failure."""
    events = []

    class ScriptedAdapter:
        def __init__(self, *, fail=False):
            self.fail = fail

        def prepare(self, settings):
            events.append("prepare")

        def run_turn(self, session, context, *, purpose, run_id):
            events.append(("run_turn", purpose, run_id))
            if self.fail:
                raise RuntimeError("simulated adapter crash")
            return {
                "schema_version": 1,
                "contract_type": "normalized_turn_outcome",
                "run_id": run_id,
                "purpose": purpose,
                "ok": True,
                "text": "Updated 01-rules.md.",
                "finish_reason": "stop",
                "tool_calls": 2,
                "usage_observed": {
                    "input": 40,
                    "output": 12,
                    "reasoning": 0,
                    "cache_read": None,
                    "cache_write": None,
                },
            }

        def close_session(self, session):
            events.append("close_session")

    adapter = ScriptedAdapter(fail=False)
    outcome = _agent(
        "execute_with_adapter",
        adapter,
        settings=object(),
        session=object(),
        context={"library_id": LIBRARY_A},
        purpose="maintain",
        run_id=RUN_1,
    )
    _schema_validator().validate(outcome)
    assert events == ["prepare", ("run_turn", "maintain", RUN_1), "close_session"]

    events.clear()
    failing = ScriptedAdapter(fail=True)
    with pytest.raises(RuntimeError):
        _agent(
            "execute_with_adapter",
            failing,
            settings=object(),
            session=object(),
            context={"library_id": LIBRARY_A},
            purpose="maintain",
            run_id=RUN_1,
        )
    assert "close_session" in events


@pytest.mark.parametrize(
    ("status", "source_count", "wiki_count", "ok"),
    [
        ("source_grounded", 1, 0, True),
        ("mixed_source_and_personal", 1, 1, True),
        ("personal_wiki_only", 0, 1, True),
        ("insufficient_evidence", 0, 0, True),
        ("failed", 0, 0, False),
    ],
)
def test_query_schema_enforces_basis_and_ref_counts(status, source_count, wiki_count, ok):
    source = {
        "library_id": LIBRARY_A,
        "source_id": SOURCE_1,
        "version": 1,
        "filename": "policy.md",
        "start_line": 1,
        "end_line": 2,
        "content_sha256": DIGEST_A,
    }
    wiki_ref = {
        "ref_kind": "wiki_passage",
        "library_id": LIBRARY_A,
        "filename": "01-notes.md",
        "content_sha256": DIGEST_B,
        "knowledge_revision": 1,
        "start_line": 1,
        "end_line": 2,
    }
    result = {
        "schema_version": 1,
        "contract_type": "personal_query_result",
        "mode": "personal_query",
        "question": "Q",
        "answer": "A",
        "grounding_status": status,
        "source_references": [source] * source_count,
        "wiki_references": [wiki_ref] * wiki_count,
        "run_ok": ok,
    }
    validator = _schema_validator()
    validator.validate(result)
    assert not validator.is_valid({**result, "mode": "ask"})
    assert not validator.is_valid({**result, "run_ok": not ok})
    assert not validator.is_valid({**result, "source_references": [source] * (1 - source_count)})
    assert not validator.is_valid({**result, "wiki_references": [wiki_ref] * (1 - wiki_count)})
