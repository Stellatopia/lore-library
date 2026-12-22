"""Reading the provider key through the authorized command.

The key is the standard output of ``LORE_LIBRARY_TOKEN_COMMAND``. It is read again for every
attempt of a model call, lives only in the memory of that attempt and goes into no argument, file,
log or record.
"""

import os
import subprocess

# Copied on purpose from ``lore_library/knowledge/opencode.py``, which the PostgreSQL path keeps
# using unchanged: the credential command needs the operator's own tool configuration, and no other
# value of the service environment reaches it.
CREDENTIAL_ENV = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "HOME",
    "USER",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
)
# Seconds given to the command. It is not part of LORE_LIBRARY_MODEL_TIMEOUT_S, which bounds one
# attempt from the moment the connection starts, after the key has been read.
CREDENTIAL_TIMEOUT = 60
UNAVAILABLE = "runtime-unavailable"  # the one code read_key raises; llm.py has the other three


def read_key(token_command, env=None):
    """The provider key: what ``token_command`` prints, without leading or trailing whitespace.

    ``token_command`` is the argument sequence. ``env`` is the environment to read, ``os.environ``
    by default; the command itself receives only the variables ``CREDENTIAL_ENV`` names. A command
    that cannot run, exits with anything but 0, does not answer in time or prints nothing but
    whitespace raises ``ModelError``. So does one whose output is not one printable ASCII word
    without whitespace or control characters: it goes into an HTTP header as it is, and the library
    that refuses the header names the whole value in its error. Nothing of what the command printed
    is in ``ModelError`` or in its traceback: the command is raised away with ``from None`` because
    a chained ``CalledProcessError`` carries its output.
    """
    from lore_library.knowledge.llm import ModelError  # here: that module imports this one

    env = os.environ if env is None else env
    child_env = {name: env[name] for name in CREDENTIAL_ENV if name in env}
    try:
        key = subprocess.run(
            list(token_command),
            env=child_env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",  # output that is not UTF-8 is refused below, not raised here
            timeout=CREDENTIAL_TIMEOUT,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, IndexError):  # IndexError: no command given
        raise ModelError(UNAVAILABLE, "credential command failed") from None
    if not key:
        raise ModelError(UNAVAILABLE, "credential command returned an empty key")
    if not key.isascii() or any(not 0x21 <= ord(character) <= 0x7E for character in key):
        raise ModelError(UNAVAILABLE, "credential command returned a key that is not one ASCII word")
    return key
