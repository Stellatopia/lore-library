"""External runtime configuration (OpenCode, QMD, the authorized LLM provider).

Everything mutable lives under LORE_LIBRARY_RUNTIME_DIR: OpenCode config/sessions/logs and the QMD
index. Credentials never touch the disk: the API key is read from the authorized credential command
when a run starts and passed to the child process through its environment only.
The configuration requests restricted tools. Effective isolation and provider/plugin behavior must
be verified before real execution; the configuration is not an OS sandbox.
"""

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from lore_library.knowledge.evidence import capture_config_from_env

PLUGIN_SOURCE = Path(__file__).with_name("plugin")
# The pinned runtime: its plugin SDK must be preinstalled at exactly this version.
RUNTIME_VERSION = "1.19.6"
# Initial-profile client context bound used with an output limit; not a provider maximum.
MODEL_CONTEXT_LIMIT = 200_000
MODEL_OUTPUT_CEILING = 32_000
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
    base_url: str = ""  # explicit provider endpoint required for model execution
    api_url: str = "http://127.0.0.1:8000"
    run_timeout: int = 900
    variant: str = ""  # the exact supported reasoning variant, or undeclared
    output_limit: int | str | None = None  # tokens; None leaves the runtime default, a str is invalid
    variant_set: bool = False  # the variable was present: an empty variant is then invalid
    capture: dict | None = None  # private observation capture: None when disabled (PR #49)

    @classmethod
    def from_env(cls):
        # Capture configuration is validated first: a partial or invalid pair refuses startup even
        # when no runtime directory is configured (it can never be enabled by a request or tool).
        capture = capture_config_from_env(os.environ)
        directory = os.environ.get("LORE_LIBRARY_RUNTIME_DIR", "")
        opencode = os.environ.get("LORE_LIBRARY_OPENCODE_BIN", "")
        qmd = os.environ.get("LORE_LIBRARY_QMD_BIN", "")
        if not directory:
            return None
        model = os.environ.get("LORE_LIBRARY_MODEL", "").strip()
        # An absent variable keeps the default; a present value is taken as written, never defaulted.
        variant = os.environ.get("LORE_LIBRARY_MODEL_VARIANT", "")
        raw_limit = os.environ.get("LORE_LIBRARY_MODEL_OUTPUT_LIMIT")
        output_limit = raw_limit  # absent, or invalid unless proven to be a supported integer
        if raw_limit is not None and re.fullmatch(r"[0-9]+", raw_limit):
            # Strip leading zeros before conversion; never parse an unbounded integer.
            digits = raw_limit.lstrip("0")
            if digits and len(digits) <= len(str(MODEL_OUTPUT_CEILING)):
                candidate = int(digits)
                if candidate <= MODEL_OUTPUT_CEILING:
                    output_limit = candidate
        return cls(
            runtime_dir=Path(directory).resolve(),
            opencode_bin=Path(opencode).resolve() if opencode else None,
            qmd_bin=Path(qmd).resolve() if qmd else None,
            model=model,
            variant=variant,
            variant_set="LORE_LIBRARY_MODEL_VARIANT" in os.environ,
            output_limit=output_limit,
            token_command=tuple(shlex.split(os.environ.get("LORE_LIBRARY_TOKEN_COMMAND", ""))),
            base_url=os.environ.get("LORE_LIBRARY_LLM_BASE_URL", "").strip(),
            api_url=os.environ.get("LORE_LIBRARY_API_URL", "http://127.0.0.1:8000"),
            capture=capture,
        )

    @property
    def provider_id(self):
        return self.model.split("/", 1)[0]

    @property
    def model_id(self):
        return self.model.split("/", 1)[1]

    def model_ready(self):
        """Reject incomplete model configuration; lexical-only use remains independent."""
        provider, separator, model = self.model.partition("/")
        try:
            endpoint = urlsplit(self.base_url)
            port = endpoint.port
        except ValueError:
            return False
        return (
            self.opencode_bin is not None
            and self.opencode_bin.is_file()
            and os.access(self.opencode_bin, os.X_OK)
            and bool(separator and provider and model and self.token_command and self.token_command[0])
            and not any(char.isspace() for char in self.model + self.base_url)
            and endpoint.scheme in {"http", "https"}
            and bool(endpoint.hostname)
            and endpoint.username is None
            and endpoint.password is None
            and not endpoint.query
            and not endpoint.fragment
            and (port is None or port > 0)
            and self.variant in (("low",) if self.variant_set else ("", "low"))
            and (
                self.output_limit is None
                or (type(self.output_limit) is int and 1 <= self.output_limit <= MODEL_OUTPUT_CEILING)
            )
        )

    def qmd_ready(self):
        """Lexical retrieval needs the QMD binary; no model or credential command is involved."""
        return self.qmd_bin is not None and self.qmd_bin.is_file() and os.access(self.qmd_bin, os.X_OK)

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
                        "baseURL": self.base_url,
                        "apiKey": "{env:" + KEY_ENV + "}",
                        "timeout": 600000,
                    },
                    "models": {self.model_id: self.model_declaration()},
                },
            },
            "permission": dict(PERMISSIONS),
        }

    def model_declaration(self):
        """The selected model as declared to the runtime; undeclared settings stay undeclared."""
        declaration = {"name": self.model_id}
        if self.variant:
            declaration["variants"] = {"low": {"reasoningEffort": "low"}}
        if self.output_limit is not None:
            declaration["limit"] = {"context": MODEL_CONTEXT_LIMIT, "output": self.output_limit}
        return declaration

    @property
    def config_dir(self):
        return self.opencode_home / "config" / "opencode"

    @property
    def catalog_file(self):
        return self.opencode_home / "cache" / "opencode" / "models.json"

    def prepare(self):
        """Materialize the plugin and config into the runtime directory (idempotent)."""
        home = self.opencode_home
        plugin = home / "plugin"
        plugin.mkdir(parents=True, exist_ok=True)
        target = plugin / "index.js"
        source = (PLUGIN_SOURCE / "index.js").read_text(encoding="utf-8")
        if not target.exists() or target.read_text(encoding="utf-8") != source:
            target.write_text(source, encoding="utf-8")
        config_dir = self.config_dir
        config_dir.mkdir(parents=True, exist_ok=True)
        config_file = config_dir / "opencode.json"
        config = json.dumps(self.opencode_config(), indent=2)
        if not config_file.exists() or config_file.read_text(encoding="utf-8") != config:
            config_file.write_text(config, encoding="utf-8")
        for name in ("data", "cache", "state", "generate", "ask", "runs"):
            (home / name).mkdir(parents=True, exist_ok=True)
