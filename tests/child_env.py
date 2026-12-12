"""Sanitized observation of a model child process, shared by the scripted driver and the real wrapper.

A complete child environment is never written to disk: the model child receives a live run token
and the provider key. An observation holds key names only, an allowlist of non-secret values and
sentinel facts about the secrets.
"""

import json
import os

RUN_TOKEN = "LORE_RUNTIME_TOKEN"
MODEL_KEY = "LORE_LIBRARY_LLM_API_KEY"
MIN_RUN_TOKEN_LENGTH = 32
SAFE_VALUES = (
    "LORE_RUNTIME_API_URL",
    "LORE_RUNTIME_MODE",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "OPENCODE_DISABLE_PROJECT_CONFIG",
    "OPENCODE_DISABLE_MODELS_FETCH",
)


def observe(environ, cwd, *, expected_model_key=None):
    """What may be recorded about one child process; ``expected_model_key`` is given by the fake rig only."""
    keys = sorted(environ)
    token = environ.get(RUN_TOKEN, "")
    sentinels = {
        "has_run_token": bool(token),
        "run_token_long_enough": len(token) >= MIN_RUN_TOKEN_LENGTH,
        "has_model_key": bool(environ.get(MODEL_KEY)),
    }
    if expected_model_key is not None:
        sentinels["model_key_is_expected"] = environ.get(MODEL_KEY) == expected_model_key
    return {
        "cwd": cwd,
        "env_keys": keys,
        "env": {name: environ[name] for name in SAFE_VALUES if name in environ},
        "sentinels": sentinels,
    }


def record_file(path, *, expected_model_key=None):
    """Write the sanitized observation of this process to ``path`` (one file per wrapper process)."""
    target = f"{path}.{os.getpid()}.json"
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(observe(os.environ, os.getcwd(), expected_model_key=expected_model_key), handle)
