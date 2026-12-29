"""One private, short-lived handoff to the optional Crab extraction hook. Standard library only."""

import json
import os
import re
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

BOUND = re.compile(r"lore-([a-f0-9]{32})-([a-f0-9]{64})-g[1-9][0-9]*")


def digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _wire(plan):
    # Context and decisions from other originals stay in Lore. Bind their digest to this insert.
    return {
        "proof": digest(plan),
        "records": [{key: r[key] for key in ("names", "keys", "quotes")} for r in plan["records"]],
    }


def prefix(network, item_key, plan):
    return f"lore-{digest([str(network), item_key])[:32]}-{digest(_wire(plan))}"


def _directory():
    path = Path(os.environ["LORE_LIBRARY_BINDING_DIR"])
    if not path.is_absolute() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise PermissionError("binding directory must be absolute and private")
    return path


@contextmanager
def offer(source, plan):
    """Only the duration of one HTTP insert, including completion polling."""
    if not BOUND.fullmatch(source):
        raise ValueError("invalid binding identity")
    path = _directory() / source
    receipt = path.with_suffix(".seen")
    stream = path.open("x")
    try:
        with stream:
            json.dump(_wire(plan), stream)
        yield receipt
    finally:
        receipt.unlink(missing_ok=True)
        path.unlink(missing_ok=True)


def for_source(source):
    match = BOUND.fullmatch(source)
    if not match:
        return lambda *_: None
    path = _directory() / source
    try:
        plan = json.loads(path.read_text())
    except FileNotFoundError:
        # During removal no obsolete document is authorized to re-create an association.
        return lambda *_: None
    if digest(plan) != match[2]:
        raise ValueError("wrong source binding")
    path.with_suffix(".seen").touch()

    def bind(description, *names):
        # A description must locate this actual occurrence. Never pick the first same-name row.
        found = {
            tuple(record["keys"])
            for record in plan["records"]
            if record["names"] == list(names) and description in record["quotes"]
        }
        return found.pop() if len(found) == 1 else None

    return bind
