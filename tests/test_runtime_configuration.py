"""Static model configuration and credential refusal without running OpenCode."""

import json
import shutil
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from conftest import seed_scripted_runtime_assets

from lore_library.knowledge import opencode
from lore_library.knowledge.runtime import RuntimeSettings


@pytest.fixture
def settings(tmp_path):
    binary = tmp_path / "opencode-bin"
    binary.touch()
    binary.chmod(0o700)
    return RuntimeSettings(
        runtime_dir=tmp_path,
        opencode_bin=binary,
        qmd_bin=None,
        model="test-provider/test-model",
        token_command=("test-credential",),
        base_url="http://127.0.0.1:1/v1",
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"model": ""},
        {"model": "bad"},
        {"model": "/model"},
        {"model": "provider/"},
        {"base_url": ""},
        {"base_url": "file:///tmp/provider"},
        {"base_url": "https://user:password@example.invalid/v1"},
        {"base_url": "https://example.invalid:bad/v1"},
        {"token_command": ()},
    ],
)
def test_invalid_model_configuration_is_refused(settings, changes):
    invalid = replace(settings, **changes)
    assert not invalid.model_ready()
    with pytest.raises(opencode.OpenCodeError):
        opencode.prepare(invalid)


def test_explicit_endpoint_and_credential_environment(settings, monkeypatch):
    assert settings.model_ready()
    config = settings.opencode_config()
    assert config["provider"]["test-provider"]["options"]["baseURL"] == settings.base_url
    monkeypatch.setenv("OMP_UNRELATED_SECRET", "synthetic-sentinel")
    monkeypatch.setenv("GH_TOKEN", "synthetic-sentinel")

    def credential_command(*args, **kwargs):
        assert set(kwargs["env"]) <= set(opencode.CREDENTIAL_ENV)
        assert "OMP_UNRELATED_SECRET" not in kwargs["env"]
        assert "GH_TOKEN" not in kwargs["env"]
        return SimpleNamespace(stdout="synthetic-key\n")

    monkeypatch.setattr(opencode.subprocess, "run", credential_command)
    assert opencode._credential(settings) == "synthetic-key"


def test_empty_credential_is_refused(settings, monkeypatch):
    monkeypatch.setattr(opencode.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=" \n"))
    with pytest.raises(opencode.OpenCodeError, match="empty key"):
        opencode._credential(settings)


@pytest.mark.parametrize("variant, output", [("", None), ("low", None), ("", 1), ("low", 32000)])
def test_declared_variant_and_output_limit_reach_the_runtime_configuration(settings, variant, output):
    bounded = replace(settings, variant=variant, output_limit=output)
    assert bounded.model_ready()
    expected = {"name": "test-model"}
    if variant:
        expected["variants"] = {"low": {"reasoningEffort": "low"}}
    if output is not None:
        expected["limit"] = {"context": 200000, "output": output}
    model = bounded.opencode_config()["provider"]["test-provider"]["models"]["test-model"]
    assert model == expected


@pytest.fixture
def prepared_settings(settings, monkeypatch):
    seed_scripted_runtime_assets(settings.runtime_dir)
    monkeypatch.setattr(opencode.shutil, "which", lambda name: "/usr/bin/" + name)
    opencode.prepare(settings)
    return settings


@pytest.fixture
def session():
    return SimpleNamespace(token="t" * 32, mode="generate", library_id="synthetic")


def forbid_model_start(monkeypatch):
    def nothing_runs(*args, **kwargs):
        pytest.fail("no credential command and no model process may run")

    monkeypatch.setattr(opencode, "_credential", nothing_runs)
    monkeypatch.setattr(opencode.subprocess, "Popen", nothing_runs)


def assert_refused(settings, session, stage, match=None):
    # The two entry points are exercised independently. The first refusal cannot mask the second.
    with pytest.raises(opencode.OpenCodeError, match=match):
        if stage == "prepare":
            opencode.prepare(settings)
        else:
            opencode.run(settings, session, "synthetic prompt", "refused")


@pytest.mark.parametrize("stage", ["prepare", "run"])
@pytest.mark.parametrize(
    "changes",
    [
        {"variant": "high"},
        {"variant": "LOW"},
        {"variant": "low "},
        {"variant": "medium"},
        {"output_limit": 0},
        {"output_limit": -1},
        {"output_limit": 32001},
        {"output_limit": "32000"},
        {"output_limit": True},
        {"output_limit": 8192.5},
        {"variant": "high", "output_limit": 32000},
    ],
)
def test_invalid_variant_and_output_limit_are_refused_before_credential_and_launch(
    prepared_settings, session, stage, changes, monkeypatch
):
    invalid = replace(prepared_settings, **changes)
    assert not invalid.model_ready()
    forbid_model_start(monkeypatch)
    assert_refused(invalid, session, stage)


def configure_environment(settings, monkeypatch):
    for name, setting in (
        ("LORE_LIBRARY_RUNTIME_DIR", settings.runtime_dir),
        ("LORE_LIBRARY_OPENCODE_BIN", settings.opencode_bin),
        ("LORE_LIBRARY_MODEL", settings.model),
        ("LORE_LIBRARY_TOKEN_COMMAND", "test-credential"),
        ("LORE_LIBRARY_LLM_BASE_URL", settings.base_url),
    ):
        monkeypatch.setenv(name, str(setting))
    monkeypatch.delenv("LORE_LIBRARY_MODEL_VARIANT", raising=False)
    monkeypatch.delenv("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", raising=False)


@pytest.mark.parametrize(
    "variant, output, expected",
    [
        (None, None, {"name": "test-model"}),
        ("low", None, {"name": "test-model", "variants": {"low": {"reasoningEffort": "low"}}}),
        (None, "1", {"name": "test-model", "limit": {"context": 200000, "output": 1}}),
        (
            "low",
            "32000",
            {
                "name": "test-model",
                "variants": {"low": {"reasoningEffort": "low"}},
                "limit": {"context": 200000, "output": 32000},
            },
        ),
    ],
)
def test_optional_settings_from_environment(settings, monkeypatch, variant, output, expected):
    configure_environment(settings, monkeypatch)
    if variant is not None:
        monkeypatch.setenv("LORE_LIBRARY_MODEL_VARIANT", variant)
    if output is not None:
        monkeypatch.setenv("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", output)
    configured = RuntimeSettings.from_env()
    assert configured.model_ready()
    assert configured.opencode_config()["provider"]["test-provider"]["models"]["test-model"] == expected


@pytest.mark.parametrize("stage", ["prepare", "run"])
@pytest.mark.parametrize(
    "name, value",
    [
        ("LORE_LIBRARY_MODEL_VARIANT", ""),
        ("LORE_LIBRARY_MODEL_VARIANT", "high"),
        ("LORE_LIBRARY_MODEL_VARIANT", "low "),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", ""),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "0"),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "32001"),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "abc"),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "1.5"),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", " 1"),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", "+1"),
    ],
)
def test_present_invalid_environment_setting_is_not_defaulted(
    prepared_settings, session, stage, name, value, monkeypatch
):
    configure_environment(prepared_settings, monkeypatch)
    monkeypatch.setenv(name, value)
    invalid = RuntimeSettings.from_env()
    assert not invalid.model_ready()
    forbid_model_start(monkeypatch)
    assert_refused(invalid, session, stage)


def test_child_environment_disables_inherited_instructions_and_catalog_fetch(
    prepared_settings, session, monkeypatch
):
    """The service environment neither enables nor disables these: the values are fixed."""
    monkeypatch.setattr(opencode, "_credential", lambda settings: "synthetic-key")
    monkeypatch.setenv("OPENCODE_DISABLE_PROJECT_CONFIG", "false")
    monkeypatch.delenv("OPENCODE_DISABLE_MODELS_FETCH", raising=False)
    env = opencode._environment(prepared_settings, session)
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert env["OPENCODE_DISABLE_MODELS_FETCH"] == "1"


@pytest.mark.parametrize("stage", ["prepare", "run"])
@pytest.mark.parametrize("entry", ["AGENTS.md", "CLAUDE.md", "opencode.jsonc", "rules", "agents/plan.md"])
def test_unexpected_runtime_configuration_entry_refuses_the_run(
    prepared_settings, session, stage, entry, monkeypatch
):
    # Mutate an already prepared runtime: this must also fail between successive model turns.
    placed = prepared_settings.opencode_home / "config" / "opencode" / entry
    placed.parent.mkdir(parents=True, exist_ok=True)
    if entry == "rules":
        placed.mkdir()
    else:
        placed.write_text("synthetic sentinel", encoding="utf-8")
    forbid_model_start(monkeypatch)
    assert_refused(prepared_settings, session, stage)
    assert placed.exists()


def catalog_path(settings):
    return settings.opencode_home / "cache" / "opencode" / "models.json"


@pytest.mark.parametrize("stage", ["prepare", "run"])
@pytest.mark.parametrize("bad_content", [None, "", "{}", "[]", "{", '{"synthetic":{"models":{}}}'])
def test_missing_or_malformed_model_catalog_refuses_the_run(
    prepared_settings, session, stage, bad_content, monkeypatch
):
    path = catalog_path(prepared_settings)
    if bad_content is None:
        path.unlink()
    else:
        path.write_text(bad_content, encoding="utf-8")
    forbid_model_start(monkeypatch)
    assert_refused(prepared_settings, session, stage)


@pytest.mark.parametrize("stage", ["prepare", "run"])
@pytest.mark.parametrize("problem", ["missing", "empty", "wrong-version", "missing-entrypoint"])
def test_missing_or_invalid_sdk_refuses_the_run(prepared_settings, session, stage, problem, monkeypatch):
    sdk = prepared_settings.opencode_home / "config" / "opencode" / "node_modules"
    plugin = sdk / "@opencode-ai" / "plugin"
    if problem in {"missing", "empty"}:
        shutil.rmtree(sdk)
        if problem == "empty":
            sdk.mkdir()
    elif problem == "wrong-version":
        package = plugin / "package.json"
        data = json.loads(package.read_text(encoding="utf-8"))
        data["version"] = "0.0.0"
        package.write_text(json.dumps(data), encoding="utf-8")
    else:
        (plugin / "dist" / "index.js").unlink()
    forbid_model_start(monkeypatch)
    assert_refused(prepared_settings, session, stage)


@pytest.mark.parametrize("stage", ["prepare", "run"])
@pytest.mark.parametrize(
    "relative", ["cache/opencode/models.json", "config/opencode/opencode.json", "plugin/index.js"]
)
def test_runtime_asset_symlink_escape_refused(
    prepared_settings, session, stage, relative, tmp_path, monkeypatch
):
    path = prepared_settings.opencode_home / relative
    original = path.read_bytes()
    external = tmp_path.parent / (tmp_path.name + "-external-" + path.name)
    external.write_bytes(original)
    path.unlink()
    path.symlink_to(external)
    try:
        forbid_model_start(monkeypatch)
        assert_refused(prepared_settings, session, stage)
        assert external.read_bytes() == original
    finally:
        external.unlink()


def test_generated_configuration_and_scripted_assets_admitted(prepared_settings):
    # Only a synthetic structural fixture: actual SDK loading and wire tools are separate verification.
    opencode.prepare(prepared_settings)


def test_timeout_does_not_leave_owned_wrapper_child_running(prepared_settings, session, monkeypatch):
    """A synthetic wrapper spawns a child that would leave an observable late marker if leaked."""
    marker = prepared_settings.runtime_dir / "late-child"
    started = prepared_settings.runtime_dir / "child-started"
    child_code = "import time; from pathlib import Path; time.sleep(3); Path(" + repr(str(marker)) + ").touch()"
    wrapper = prepared_settings.opencode_bin
    wrapper.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"Path({str(started)!r}).touch()\n"
        "time.sleep(10)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(opencode, "_credential", lambda settings: "synthetic-key")
    trace = opencode.run(replace(prepared_settings, run_timeout=1), session, "synthetic", "timeout")
    assert started.exists(), "the wrapper must actually have spawned a child"
    assert trace["timed_out"] is True and trace["ok"] is False
    time.sleep(3.5)
    assert not marker.exists(), "an owned model descendant continued running after timeout"
