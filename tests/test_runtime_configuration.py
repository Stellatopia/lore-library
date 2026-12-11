"""Static model configuration and credential refusal without running OpenCode."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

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


def test_declared_variant_and_output_limit_reach_the_runtime_configuration(settings):
    bounded = replace(settings, variant="low", output_limit=32000)
    assert bounded.model_ready()
    model = bounded.opencode_config()["provider"]["test-provider"]["models"]["test-model"]
    assert model["variants"] == {"low": {"reasoningEffort": "low"}}
    assert model["limit"] == {"context": 200000, "output": 32000}
    unset = settings.opencode_config()["provider"]["test-provider"]["models"]["test-model"]
    assert unset == {"name": "test-model"}  # unset keeps the runtime's own default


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
    settings, changes, monkeypatch
):
    def nothing_runs(*args, **kwargs):
        raise AssertionError("no credential command and no model process may run")

    monkeypatch.setattr(opencode.subprocess, "run", nothing_runs)
    monkeypatch.setattr(opencode.subprocess, "Popen", nothing_runs)
    invalid = replace(settings, **changes)
    assert not invalid.model_ready()
    with pytest.raises(opencode.OpenCodeError):
        opencode.prepare(invalid)
        opencode.run(invalid, None, "prompt", "name")


@pytest.mark.parametrize(
    "value, expected", [("32000", 32000), ("0", None), ("32001", None), ("abc", None), ("", None)]
)
def test_output_limit_is_read_from_the_environment(settings, monkeypatch, value, expected):
    for name, setting in (
        ("LORE_LIBRARY_RUNTIME_DIR", settings.runtime_dir),
        ("LORE_LIBRARY_OPENCODE_BIN", settings.opencode_bin),
        ("LORE_LIBRARY_MODEL", settings.model),
        ("LORE_LIBRARY_TOKEN_COMMAND", "test-credential"),
        ("LORE_LIBRARY_LLM_BASE_URL", settings.base_url),
        ("LORE_LIBRARY_MODEL_VARIANT", "low"),
        ("LORE_LIBRARY_MODEL_OUTPUT_LIMIT", value),
    ):
        monkeypatch.setenv(name, str(setting))
    from_env = RuntimeSettings.from_env()
    assert from_env.output_limit == expected
    assert from_env.model_ready() is (expected is not None)


def test_child_environment_disables_inherited_instructions_and_catalog_fetch(settings, monkeypatch):
    """The service environment neither enables nor disables these: the values are fixed."""
    monkeypatch.setattr(opencode, "_credential", lambda settings: "synthetic-key")
    monkeypatch.setenv("OPENCODE_DISABLE_PROJECT_CONFIG", "false")
    monkeypatch.delenv("OPENCODE_DISABLE_MODELS_FETCH", raising=False)
    session = SimpleNamespace(token="t" * 32, mode="generate")
    env = opencode._environment(settings, session)
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert env["OPENCODE_DISABLE_MODELS_FETCH"] == "1"


@pytest.mark.parametrize("entry", ["AGENTS.md", "CLAUDE.md", "opencode.jsonc", "rules", "agents/plan.md"])
def test_unexpected_runtime_configuration_entry_refuses_the_run(settings, entry, monkeypatch):
    """The runtime reads instruction files from its configuration directory regardless of its flags."""
    settings.prepare()
    placed = settings.opencode_home / "config" / "opencode" / entry
    placed.parent.mkdir(parents=True, exist_ok=True)
    placed.mkdir() if "." not in placed.name else placed.write_text("sentinel", encoding="utf-8")

    def nothing_runs(*args, **kwargs):
        raise AssertionError("no credential command and no model process may run")

    monkeypatch.setattr(opencode.subprocess, "run", nothing_runs)
    monkeypatch.setattr(opencode.subprocess, "Popen", nothing_runs)
    monkeypatch.setattr(opencode.shutil, "which", lambda name: "/usr/bin/" + name)
    with pytest.raises(opencode.OpenCodeError, match="unexpected"):
        opencode.prepare(settings)


def catalog(settings):
    """The catalog cache as a deployment preinstalls it."""
    path = settings.opencode_home / "cache" / "opencode" / "models.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")


def test_generated_runtime_configuration_directory_is_admitted(settings, monkeypatch):
    monkeypatch.setattr(opencode.shutil, "which", lambda name: "/usr/bin/" + name)
    settings.prepare()
    catalog(settings)
    opencode.prepare(settings)  # the generated configuration is admitted
    (settings.opencode_home / "config" / "opencode" / "node_modules").mkdir()
    opencode.prepare(settings)  # so is an installed plugin SDK


def test_missing_model_catalog_cache_refuses_the_run(settings, monkeypatch):
    """Without a preinstalled catalog the runtime fetches a public one itself, flag or no flag."""

    def nothing_runs(*args, **kwargs):
        raise AssertionError("no credential command and no model process may run")

    monkeypatch.setattr(opencode.subprocess, "run", nothing_runs)
    monkeypatch.setattr(opencode.subprocess, "Popen", nothing_runs)
    monkeypatch.setattr(opencode.shutil, "which", lambda name: "/usr/bin/" + name)
    settings.prepare()
    with pytest.raises(opencode.OpenCodeError, match="catalog"):
        opencode.prepare(settings)
