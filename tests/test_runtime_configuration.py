"""Static model configuration and credential refusal without running OpenCode."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from lore_library.knowledge import opencode
from lore_library.knowledge.runtime import RuntimeSettings


@pytest.fixture
def settings(tmp_path):
    binary = tmp_path / "opencode"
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
