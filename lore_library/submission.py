"""Opt-in agent-verified upload. Validate the entire envelope before any persistence."""

import base64
import json
from datetime import date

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


CLAIMS = ("publisher", "published_at", "origin", "basis", "scope", "valid_from", "valid_until")
REQUIRED = {"original", "sha256", "save", "statements"}


def _claims(envelope):
    if not isinstance(envelope, dict) or not REQUIRED <= set(envelope) <= REQUIRED.union(CLAIMS):
        raise ValueError
    if set(envelope) == REQUIRED:
        return None
    fields = {key: envelope.get(key) for key in CLAIMS}
    for name, value in fields.items():
        if value is None:
            continue
        if type(value) is not str or not value.strip() or len(value.encode()) > 2048 or "\x00" in value:
            raise ValueError
        if (
            name in ("published_at", "valid_from", "valid_until")
            and date.fromisoformat(value).isoformat() != value
        ):
            raise ValueError
    start, end = fields["valid_from"], fields["valid_until"]
    if (start or end) and not fields["basis"]:
        raise ValueError
    if start and end and end <= start:
        raise ValueError
    return fields | {"verification": "unverified"}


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
        return mode, data, None, None
    if mode != "agent-verified" or "digest" in headers:
        raise Problem("invalid-input")
    try:
        value = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_bad_number,
            parse_float=_bad_number,
        )
        origin = _claims(value)
        original = base64.b64decode(value["original"], validate=True)
        verified = verify_submission(
            original, declared_sha256=value["sha256"], requested=value["save"], statements=value["statements"]
        )
    except (ValueError, RecursionError, TypeError, OverflowError):
        raise Problem("invalid-input") from None
    return "agent", original, len(verified), origin
