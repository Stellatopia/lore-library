"""Locate a statement in an original, and accept an externally parsed result against it (LL #62, #63).

Pure functions over the stored bytes. Nothing here reads a file, calls a model, follows a link or
runs anything found in a document. A located statement is always the exact text of the original
span: numbers keep their sign, decimals, separators and unit as written, because no value is ever
parsed into a number. What cannot be located exactly is refused, never approximated.

Locators (all 1-based, inclusive):

- ``{"kind": "lines", "start_line": n, "end_line": m}`` for TXT and MD (and any text original)
- ``{"kind": "text", "fragment": "..."}`` for a fragment that occurs exactly once
- ``{"kind": "csv", "record": r, "field": c}`` for a CSV cell (record 1 is the header row)
- ``{"kind": "jsonl", "line": n, "key": "..."}`` for a value on one JSON Lines line
- ``{"kind": "json", "key": "..."}`` for a value under a key that occurs once in a JSON document
- ``{"kind": "html", "fragment": "..."}`` for a text fragment of an HTML snapshot outside scripts
  and styles, where the fragment occurs exactly once in that visible text
"""

import csv
import hashlib
import json
import re
from html.parser import HTMLParser

KINDS = ("lines", "text", "csv", "jsonl", "json", "html")
_SKIPPED = ("script", "style")


class NotLocated(ValueError):
    """The statement cannot be located exactly in this original. ``reason`` says why."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _text(data):
    if not isinstance(data, (bytes, bytearray)):
        raise NotLocated("not_bytes")
    try:
        return bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        raise NotLocated("not_utf8") from None


def _index(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise NotLocated(f"invalid_{name}")
    return value


def lines(data):
    """The original's lines, as the stored line numbers count them (LF; a last LF adds none)."""
    text = _text(data)
    rows = text.split("\n")
    return rows[:-1] if text.endswith("\n") else rows


def locate_lines(data, start_line, end_line):
    rows = lines(data)
    start, end = _index(start_line, "start_line"), _index(end_line, "end_line")
    if end < start:
        raise NotLocated("reversed_range")
    if end > len(rows):
        raise NotLocated("out_of_bounds")
    return {"start_line": start, "end_line": end, "text": "\n".join(rows[start - 1 : end])}


def _unique(occurrences, reason):
    if not occurrences:
        raise NotLocated(reason)
    if len(occurrences) > 1:
        raise NotLocated("ambiguous")
    return occurrences[0]


def locate_text(data, fragment):
    """A fragment that occurs exactly once in the original, with the lines it spans."""
    text = _text(data)
    if not isinstance(fragment, str) or not fragment:
        raise NotLocated("invalid_fragment")
    first = text.find(fragment)
    if first < 0:
        raise NotLocated("not_found")
    if text.find(fragment, first + 1) >= 0 or text.find(fragment) != first:
        raise NotLocated("ambiguous")
    start = text.count("\n", 0, first) + 1
    return {"start_line": start, "end_line": start + fragment.count("\n"), "text": fragment}


def locate_csv(data, record, field):
    """The exact text of one CSV cell and the original lines it occupies (quotes may span lines)."""
    text = _text(data)
    record, field = _index(record, "record"), _index(field, "field")
    pulled = []

    def feed():
        # Line ends are kept so that a quoted cell spanning lines keeps its own line break.
        for line in text.splitlines(keepends=True):
            pulled.append(line)
            yield line

    reader = csv.reader(feed())
    consumed = 0  # lines taken before this record began; a record never reads ahead of its end
    try:
        for number, row in enumerate(reader, start=1):
            start, consumed = consumed + 1, len(pulled)
            if number == record:
                if field > len(row):
                    raise NotLocated("out_of_bounds")
                return {"start_line": start, "end_line": consumed, "text": row[field - 1]}
    except csv.Error:
        raise NotLocated("malformed") from None
    raise NotLocated("out_of_bounds")


def _json_value(source, key):
    """The exact value token under ``key`` in one JSON object text, when the key occurs once."""
    pattern = re.compile(r'"(' + re.escape(key) + r')"\s*:\s*')
    found = [m for m in pattern.finditer(source) if json.loads(f'"{m.group(1)}"') == key]
    start = _unique(found, "not_found").end()
    try:
        _, end = json.JSONDecoder().raw_decode(source, start)
    except ValueError:
        raise NotLocated("malformed") from None
    return source[start:end]


def _json_object(source):
    try:
        value = json.loads(source)
    except ValueError:
        raise NotLocated("malformed") from None
    if not isinstance(value, dict):
        raise NotLocated("not_an_object")
    return value


def locate_jsonl(data, line, key):
    rows = lines(data)
    line = _index(line, "line")
    if line > len(rows):
        raise NotLocated("out_of_bounds")
    source = rows[line - 1]
    if key not in _json_object(source):
        raise NotLocated("not_found")
    return {"start_line": line, "end_line": line, "text": _json_value(source, key)}


def locate_json(data, key):
    text = _text(data)
    if key not in _json_object(text):
        raise NotLocated("not_found")
    token = _json_value(text, key)
    hits = [number for number, row in enumerate(text.split("\n"), start=1) if token in row]
    start = _unique(hits, "not_found")
    return {"start_line": start, "end_line": start + token.count("\n"), "text": token}


class _VisibleText(HTMLParser):
    """Text of an HTML snapshot outside script and style elements. Nothing is executed or fetched."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skipping = 0
        self.fragments = []  # (start_line, start_offset, text)

    def handle_starttag(self, tag, attrs):
        if tag in _SKIPPED:
            self.skipping += 1

    def handle_endtag(self, tag):
        if tag in _SKIPPED and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping and data.strip():
            line, offset = self.getpos()
            self.fragments.append((line, offset, data))


def html_fragments(data):
    """Visible text fragments of an HTML snapshot with the original line each starts on."""
    parser = _VisibleText()
    try:
        parser.feed(_text(data))
        parser.close()
    except Exception:  # the parser reports malformed markup by raising
        raise NotLocated("malformed") from None
    return [{"start_line": line, "text": text} for line, offset, text in parser.fragments]


def locate_html(data, fragment):
    if not isinstance(fragment, str) or not fragment.strip():
        raise NotLocated("invalid_fragment")
    hits = [item["start_line"] for item in html_fragments(data) if fragment in item["text"]]
    start = _unique(hits, "not_found")
    return {"start_line": start, "end_line": start + fragment.count("\n"), "text": fragment}


_LOCATORS = {
    "lines": lambda data, loc: locate_lines(data, loc.get("start_line"), loc.get("end_line")),
    "text": lambda data, loc: locate_text(data, loc.get("fragment")),
    "csv": lambda data, loc: locate_csv(data, loc.get("record"), loc.get("field")),
    "jsonl": lambda data, loc: locate_jsonl(data, loc.get("line"), loc.get("key")),
    "json": lambda data, loc: locate_json(data, loc.get("key")),
    "html": lambda data, loc: locate_html(data, loc.get("fragment")),
}


def locate(original, locator):
    """The original span a locator names: ``start_line``, ``end_line`` and its exact ``text``."""
    if not isinstance(locator, dict) or locator.get("kind") not in KINDS:
        raise NotLocated("invalid_locator")
    if set(locator) - {"kind", "start_line", "end_line", "fragment", "record", "field", "line", "key"}:
        raise NotLocated("invalid_locator")
    try:
        return _LOCATORS[locator["kind"]](original, locator)
    except TypeError:  # a missing locator field
        raise NotLocated("invalid_locator") from None


def accept_parsed(original, *, declared_sha256, locator, claimed_text):
    """Accept an externally parsed statement only when the original itself shows it.

    Returns ``{"verified": True, "source_sha256", "start_line", "end_line", "text"}`` or
    ``{"verified": False, "reason"}``. A result is never verified because the submitting side says
    so: the digest of the original must match, the locator must name one exact span, and the text
    of that span must equal the claim. The claim is compared as text, so a number that was
    rounded, re-formatted or invented does not pass.
    """
    if not isinstance(declared_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", declared_sha256):
        return {"verified": False, "reason": "invalid_digest"}
    actual = digest(original)
    if actual != declared_sha256:
        return {"verified": False, "reason": "digest_mismatch"}
    try:
        found = locate(original, locator)
    except NotLocated as refusal:
        return {"verified": False, "reason": refusal.args[0]}
    if not isinstance(claimed_text, str) or found["text"] != claimed_text:
        return {"verified": False, "reason": "text_mismatch"}
    return {"verified": True, "source_sha256": actual} | found


def save_decision(*, requested):
    """Whether an upload is saved: only the caller's explicit request decides.

    Nothing read from the content, a parsed result or a document can grant this. An instruction, a
    flag or a command inside an upload is data and has no effect on the decision.
    """
    return requested is True
