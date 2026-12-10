"""External runtime configuration (OpenCode, QMD, the authorized LLM provider).

Everything mutable lives under LORE_LIBRARY_RUNTIME_DIR: OpenCode config/sessions/logs and the QMD
index. Credentials never touch the disk: the API key is read from the authorized credential command
when a run starts and passed to the child process through its environment only.
The model has no shell and no file access; its only tools are the loopback runtime API.
"""

import json
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

PLUGIN_SOURCE = Path(__file__).with_name("plugin")
# The model, its provider endpoint and the credential command are configuration of the deployment;
# the product ships no provider default, so no run can reach a provider nobody authorized.
KEY_ENV = "LORE_LIBRARY_LLM_API_KEY"
PERMISSIONS = {
    name: "deny"
    for name in (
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
    )
}


@dataclass(frozen=True)
class RuntimeSettings:
    runtime_dir: Path
    opencode_bin: Path | None  # the model adapter; absent when only lexical retrieval is configured
    qmd_bin: Path | None
    model: str = ""
    token_command: tuple[str, ...] = ()
    base_url: str = ""  # empty: the model's provider serves its own standard endpoint
    api_url: str = "http://127.0.0.1:8000"
    run_timeout: int = 900
    variant: str = ""  # provider-specific reasoning effort, e.g. "low"

    @classmethod
    def from_env(cls):
        directory = os.environ.get("LORE_LIBRARY_RUNTIME_DIR", "")
        opencode = os.environ.get("LORE_LIBRARY_OPENCODE_BIN", "")
        qmd = os.environ.get("LORE_LIBRARY_QMD_BIN", "")
        if not directory:
            return None
        model = os.environ.get("LORE_LIBRARY_MODEL", "").strip()
        variant = os.environ.get("LORE_LIBRARY_MODEL_VARIANT", "")
        return cls(
            runtime_dir=Path(directory).resolve(),
            opencode_bin=Path(opencode).resolve() if opencode else None,
            qmd_bin=Path(qmd).resolve() if qmd else None,
            model=model,
            variant=variant,
            token_command=tuple(shlex.split(os.environ.get("LORE_LIBRARY_TOKEN_COMMAND", ""))),
            base_url=os.environ.get("LORE_LIBRARY_LLM_BASE_URL", "").strip(),
            api_url=os.environ.get("LORE_LIBRARY_API_URL", "http://127.0.0.1:8000"),
        )

    @property
    def provider_id(self):
        return self.model.split("/", 1)[0]

    @property
    def model_id(self):
        return self.model.split("/", 1)[1]

    def model_ready(self):
        """Model execution needs its binary, an explicitly configured model and credential command."""
        return (
            self.opencode_bin is not None
            and self.opencode_bin.is_file()
            and bool(self.model and self.token_command)
        )

    def qmd_ready(self):
        """Lexical retrieval needs the QMD binary; no model or credential command is involved."""
        return self.qmd_bin is not None and self.qmd_bin.is_file()

    # -- layout ------------------------------------------------------------
    @property
    def opencode_home(self):
        return self.runtime_dir / "opencode"

    @property
    def qmd_home(self):
        return self.runtime_dir / "qmd"

    def library_wiki_dir(self, library_id):
        return self.qmd_home / "libraries" / str(library_id) / "wiki"

    def opencode_config(self):
        """The isolated OpenCode config; written before the first run of this process."""
        provider = self.provider_id
        return {
            "$schema": "https://opencode.ai/config.json",
            "model": self.model,
            "small_model": self.model,
            "instructions": [],
            "autoupdate": False,
            "share": "disabled",
            "plugin": [str(self.opencode_home / "plugin")],
            "provider": {
                provider: {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "LoreLibrary authorized provider",
                    "options": {
                        **({"baseURL": self.base_url} if self.base_url else {}),
                        "apiKey": "{env:" + KEY_ENV + "}",
                        "timeout": 600000,
                    },
                    "models": {self.model_id: {"name": self.model_id}},
                },
            },
            "permission": dict(PERMISSIONS),
        }

    def prepare(self):
        """Materialize the plugin and config into the runtime directory (idempotent)."""
        home = self.opencode_home
        plugin = home / "plugin"
        plugin.mkdir(parents=True, exist_ok=True)
        target = plugin / "index.js"
        source = (PLUGIN_SOURCE / "index.js").read_text(encoding="utf-8")
        if not target.exists() or target.read_text(encoding="utf-8") != source:
            target.write_text(source, encoding="utf-8")
        config_dir = home / "config" / "opencode"
        config_dir.mkdir(parents=True, exist_ok=True)
        config_file = config_dir / "opencode.json"
        config = json.dumps(self.opencode_config(), indent=2)
        if not config_file.exists() or config_file.read_text(encoding="utf-8") != config:
            config_file.write_text(config, encoding="utf-8")
        for name in ("data", "cache", "state", "generate", "ask", "runs"):
            (home / name).mkdir(parents=True, exist_ok=True)
