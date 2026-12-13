"""Small local JSON Schema validator reusing specs/contracts/knowledge-evaluation.schema.json.

Validates approved local evaluation artifacts (Dataset, Oracle, Operation, Ratio) using
only the Python standard library, with strict JSON decoding and RFC 3339 UTC timestamps.
"""

import json
import math
import re
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "specs" / "contracts" / "knowledge-evaluation.schema.json"
UTC_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z\Z")

METADATA_KEYS = frozenset({"$schema", "$id", "$defs", "title", "description"})
SUPPORTED_KEYS = METADATA_KEYS | frozenset(
    {
        "$ref",
        "type",
        "const",
        "enum",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "items",
        "required",
        "properties",
        "additionalProperties",
        "anyOf",
        "oneOf",
        "allOf",
        "if",
        "then",
        "else",
    }
)


@lru_cache(maxsize=1)
def _load_schema():
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=64)
def _compile_pattern(pattern):
    # JSON Schema `$` matches strictly at end-of-string, never before a trailing newline.
    anchored = re.sub(r"(?<!\\)\$$", r"\\Z", pattern)
    return re.compile(anchored)


def parse_utc_timestamp(value):
    """Parse an RFC 3339 UTC timestamp ending in ``Z`` to an exact chronological sort key."""
    if type(value) is not str:
        raise ValueError(f"timestamp must be a string: {value!r}")
    match = UTC_TS_RE.match(value)
    if match is None:
        raise ValueError(f"invalid UTC timestamp: {value!r}")
    head, frac = match.groups()
    try:
        dt = datetime.fromisoformat(head + "+00:00")
    except ValueError as exc:
        raise ValueError(f"invalid UTC timestamp: {value!r}") from exc
    return dt, Decimal(f"0.{frac}") if frac else Decimal(0)


def strict_loads(raw):
    """Strictly decode UTF-8 JSON, rejecting duplicate keys and non-finite numeric values."""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("artifact is not valid UTF-8") from exc
    elif isinstance(raw, str):
        text = raw
    else:
        raise ValueError("artifact input must be bytes or str")

    def reject_constant(token):
        raise ValueError(f"non-finite JSON constant: {token}")

    def parse_finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError(f"non-finite float: {token}")
        return value

    def reject_duplicates(pairs):
        obj = {}
        for key, val in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key}")
            obj[key] = val
        return obj

    return json.loads(
        text,
        parse_constant=reject_constant,
        parse_float=parse_finite_float,
        object_pairs_hook=reject_duplicates,
    )


def _json_equal(left, right):
    if (type(left) is bool) != (type(right) is bool):
        return False
    return left == right


def _matches_type(value, expected_type):
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return type(value) is bool
    if expected_type == "integer":
        return type(value) is int
    if expected_type == "number":
        if type(value) is int:
            try:
                return math.isfinite(value)
            except OverflowError:
                return False
        return type(value) is float and math.isfinite(value)
    if expected_type == "string":
        return type(value) is str
    if expected_type == "array":
        return type(value) is list
    if expected_type == "object":
        return type(value) is dict
    raise ValueError(f"unsupported schema type: {expected_type}")


def _validate_node(value, subschema, defs, path):
    unknown = set(subschema) - SUPPORTED_KEYS
    if unknown:
        raise ValueError(f"unsupported schema keyword(s) at {path}: {sorted(unknown)}")

    if "$ref" in subschema:
        ref = subschema["$ref"]
        prefix = "#/$defs/"
        if not isinstance(ref, str) or not ref.startswith(prefix):
            raise ValueError(f"unsupported $ref at {path}: {ref!r}")
        target = defs[ref[len(prefix) :]]
        _validate_node(value, target, defs, path)

    if "type" in subschema:
        types = subschema["type"]
        allowed = (types,) if isinstance(types, str) else tuple(types)
        if not any(_matches_type(value, t) for t in allowed):
            raise ValueError(f"{path}: expected type {allowed}, got {type(value).__name__}")

    if "const" in subschema and not _json_equal(value, subschema["const"]):
        raise ValueError(f"{path}: expected {subschema['const']!r}, got {value!r}")

    if "enum" in subschema and not any(_json_equal(value, choice) for choice in subschema["enum"]):
        raise ValueError(f"{path}: value {value!r} not in allowed enum")

    if type(value) is str:
        if "minLength" in subschema and len(value) < subschema["minLength"]:
            raise ValueError(f"{path}: string shorter than {subschema['minLength']}")
        if "maxLength" in subschema and len(value) > subschema["maxLength"]:
            raise ValueError(f"{path}: string longer than {subschema['maxLength']}")
        if "pattern" in subschema and _compile_pattern(subschema["pattern"]).search(value) is None:
            raise ValueError(f"{path}: string does not match required pattern")
        if subschema.get("format") == "date-time":
            parse_utc_timestamp(value)

    if type(value) in (int, float):
        if "minimum" in subschema and value < subschema["minimum"]:
            raise ValueError(f"{path}: value {value} below minimum {subschema['minimum']}")
        if "maximum" in subschema and value > subschema["maximum"]:
            raise ValueError(f"{path}: value {value} above maximum {subschema['maximum']}")

    if type(value) is list and "items" in subschema:
        item_schema = subschema["items"]
        for index, item in enumerate(value):
            _validate_node(item, item_schema, defs, f"{path}[{index}]")

    if type(value) is dict:
        properties = subschema.get("properties", {})
        for req in subschema.get("required", ()):
            if req not in value:
                raise ValueError(f"{path}: missing required field {req!r}")
        additional = subschema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                _validate_node(item, properties[key], defs, f"{path}.{key}")
            elif additional is False:
                raise ValueError(f"{path}: unexpected field {key!r}")
            elif isinstance(additional, dict):
                _validate_node(item, additional, defs, f"{path}.{key}")

    if "anyOf" in subschema:
        last_error = None
        for branch in subschema["anyOf"]:
            try:
                _validate_node(value, branch, defs, path)
                break
            except ValueError as exc:
                last_error = exc
        else:
            raise ValueError(f"{path}: does not match any allowed schema ({last_error})")

    if "oneOf" in subschema:
        matched = 0
        for branch in subschema["oneOf"]:
            try:
                _validate_node(value, branch, defs, path)
                matched += 1
            except ValueError:
                pass
        if matched != 1:
            raise ValueError(f"{path}: expected exactly one matching schema, got {matched}")

    if "allOf" in subschema:
        for branch in subschema["allOf"]:
            _validate_node(value, branch, defs, path)

    if "if" in subschema:
        try:
            _validate_node(value, subschema["if"], defs, path)
            cond = True
        except ValueError:
            cond = False
        branch = subschema.get("then") if cond else subschema.get("else")
        if branch is not None:
            _validate_node(value, branch, defs, path)


def validate_definition(definition_name, value):
    """Validate ``value`` against ``#/$defs/<definition_name>`` of the evaluation schema."""
    schema = _load_schema()
    defs = schema["$defs"]
    _validate_node(value, defs[definition_name], defs, definition_name)
