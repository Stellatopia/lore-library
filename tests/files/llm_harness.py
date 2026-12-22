"""What the tests of the model module share: a valid environment, a key that can be told apart
from any other text, and an ``HttpModel`` aimed at the fake endpoint.
"""

import socket
import time

from lore_library.knowledge.llm import HttpModel, ModelSettings

FAKE_KEY = "sk-synthetic-7f3d9c-key-for-tests-only"
ENV = {
    "LORE_LIBRARY_MODEL": "zhipuai-coding-plan/glm-5.4",
    "LORE_LIBRARY_LLM_BASE_URL": "https://llm.example.invalid/v1",
    "LORE_LIBRARY_TOKEN_COMMAND": f"/bin/echo {FAKE_KEY}",
}


def env_for(server=None, **changes):
    """A valid environment, aimed at ``server`` when one is given; ``changes`` on top of it
    (``None`` leaves a variable out)."""
    env = dict(ENV)
    if server is not None:
        env["LORE_LIBRARY_LLM_BASE_URL"] = server.base_url + "/v1"
    for name, value in changes.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return env


def model_for(server=None, *script, env=None, sleep=time.sleep):
    """An ``HttpModel`` on ``env`` whose endpoint answers the requests with ``script``, in order."""
    if server is not None:
        server.script.extend(script)
    return HttpModel(ModelSettings.from_env(env_for(server) if env is None else env), sleep=sleep)


def closed_port():
    """A port of the loopback interface that nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
