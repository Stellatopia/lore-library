"""Opt-in agent-verified upload. Validate the entire envelope before any persistence."""

import base64
import json

from lore_library.intake_claim import verify_submission
from lore_library.problems import Problem


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _bad_number(_value):
    raise ValueError


MEDIA = "application/vnd.lore.agent+json"
ENVELOPE_LIMIT = 1_500_000


def check(headers, data):
    """The strict marker and envelope media type must occur together."""
    fields = ("submission", "content-type", "digest", "content-encoding")
    if any(len(headers.getlist(name)) > 1 for name in fields):
        raise Problem("invalid-input")
    mode = headers.get("submission", "direct").strip().lower()
    strict = headers.get("content-type", "").split(";", 1)[0].strip().lower() == MEDIA
    if not strict:
        if mode not in ("direct", "agent"):
            raise Problem("invalid-input")
        return mode, data, None
    if mode != "agent-verified" or "digest" in headers:
        raise Problem("invalid-input")
    try:
        value = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_bad_number,
            parse_float=_bad_number,
        )
        if not isinstance(value, dict) or set(value) != {"original", "sha256", "save", "statements"}:
            raise ValueError
        original = base64.b64decode(value["original"], validate=True)
        verified = verify_submission(
            original, declared_sha256=value["sha256"], requested=value["save"], statements=value["statements"]
        )
    except (ValueError, RecursionError, TypeError, OverflowError):
        raise Problem("invalid-input") from None
    return "agent", original, len(verified)
