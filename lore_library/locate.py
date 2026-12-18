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

A key is its decoded name: ``total`` and ``\\u0074otal`` are the same key, so a document that has
both has the key twice. Text that merely looks like a key inside a string is not a key. A final
line break ends the last line; it does not start another one.
"""

import csv
import hashlib
import io
import json
import re
from html.parser import HTMLParser
from json.decoder import WHITESPACE, py_scanstring

KINDS = ("lines", "text", "csv", "jsonl", "json", "html")
_SKIPPED = ("script", "style")
_DECODER = json.JSONDecoder()
_NOT_JSON = ("NaN", "Infinity", "-Infinity")
MAX_DEPTH = 200  # levels of braces and brackets a located JSON value may have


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


def locate_text(data, fragment):
    """A fragment that occurs exactly once in the original, with the lines its characters occupy.

    A line break at the very end of the fragment ends its last line; it does not start one more.
    """
    text = _text(data)
    if not isinstance(fragment, str) or not fragment.strip():
        raise NotLocated("invalid_fragment")
    first = text.find(fragment)
    if first < 0:
        raise NotLocated("not_found")
    if text.find(fragment, first + 1) >= 0:
        raise NotLocated("ambiguous")
    start = text.count("\n", 0, first) + 1
    return {"start_line": start, "end_line": start + fragment[:-1].count("\n"), "text": fragment}


def locate_csv(data, record, field):
    """The exact text of one CSV cell and the stored lines it occupies.

    Stored lines are counted as the service counts them: by LF alone, a last LF adding none. The
    file is read in one pass with the strict CSV reader, so an unclosed quote or another strict
    error anywhere makes it damaged, whichever record was asked for.

    The reader is fed the physical lines of ``io.StringIO(text, newline="")``. Those are cut at
    CR, LF and CRLF only: not at the Unicode line separators, vertical tabs and form feeds that
    ``str.splitlines`` also cuts at, which used to turn a character of a field into a line of its
    own. A stored line number is then counted from the character offset, so a lone CR ends a
    record but leaves it on the same stored line, and a line break inside quotes keeps its own
    characters and its own line.

    A record begins where the first physical line pulled for it begins, or, when the reader
    pulls nothing new, where the record before it began.
    """
    text = _text(data)
    record, field = _index(record, "record"), _index(field, "field")
    taken_lines = []  # (offset of its first character, the line) for each physical line the reader takes

    def physical_lines():
        offset = 0
        for line in io.StringIO(text, newline=""):
            taken_lines.append((offset, line))
            offset += len(line)
            yield line

    def stored(offset):
        """The stored line holding the character at ``offset``: LFs are counted before it only."""
        return text.count("\n", 0, offset) + 1

    rows, spans, taken = [], [], 0
    try:
        for row in csv.reader(physical_lines(), strict=True):
            first = taken_lines[taken if len(taken_lines) > taken else taken - 1]
            last = taken_lines[-1]
            spans.append((stored(first[0]), stored(last[0] + len(last[1]) - 1)))
            rows.append(row)
            taken = len(taken_lines)
    except csv.Error:
        raise NotLocated("malformed") from None
    if record > len(rows):
        raise NotLocated("out_of_bounds")
    if field > len(rows[record - 1]):
        raise NotLocated("out_of_bounds")
    start, end = spans[record - 1]
    return {"start_line": start, "end_line": end, "text": rows[record - 1][field - 1]}


def _blank(source, index):
    while (match := WHITESPACE.match(source, index)) and match.end() > index:  # its own whitespace
        index = match.end()
    return index


def _walk(source, index, wanted, found, depth=0):
    """Walk one JSON value from ``index`` and return the index after it.

    For every member whose decoded name is ``wanted``, at any depth, the index where its value
    starts is appended to ``found``. Only member names count: text inside a string is never a name.

    The whole value is walked, so a bare ``NaN``, ``Infinity`` or ``-Infinity`` anywhere makes it
    malformed: those are not JSON. A string that spells them is a string and is kept as written.
    Nesting deeper than ``MAX_DEPTH`` is malformed too, instead of exhausting the interpreter's
    own recursion.
    """
    index = _blank(source, index)
    if index >= len(source):
        raise NotLocated("malformed")
    if source[index] in "{[":
        if depth >= MAX_DEPTH:
            raise NotLocated("malformed")
        opening = source[index]
        closing = "}" if opening == "{" else "]"
        index = _blank(source, index + 1)
        if source[index : index + 1] == closing:
            return index + 1
        while True:
            if opening == "{":
                if source[index : index + 1] != '"':
                    raise NotLocated("malformed")
                try:
                    name, index = py_scanstring(source, index + 1)
                except (StopIteration, ValueError):
                    raise NotLocated("malformed") from None
                index = _blank(source, index)
                if source[index : index + 1] != ":":
                    raise NotLocated("malformed")
                index = _blank(source, index + 1)
                if name == wanted:
                    found.append(index)
            index = _walk(source, index, wanted, found, depth + 1)
            index = _blank(source, index)
            if source[index : index + 1] == ",":
                index = _blank(source, index + 1)
            elif source[index : index + 1] == closing:
                return index + 1
            else:
                raise NotLocated("malformed")
    try:
        _, end = _DECODER.raw_decode(source, index)
    except ValueError:
        raise NotLocated("malformed") from None
    if source[index:end] in _NOT_JSON:
        raise NotLocated("malformed")  # the Python decoder reads these; JSON does not have them
    return end


def _json_member(source, key, *, line=None):
    """The value under ``key`` in one JSON object, as the exact text of its token and its offset."""
    if not isinstance(key, str) or not key:
        raise NotLocated("invalid_locator")
    found = []
    end = _walk(source, 0, key, found)
    if _blank(source, end) != len(source) or source.lstrip()[:1] != "{":
        raise NotLocated("malformed" if source.lstrip()[:1] != "[" else "not_an_object")
    if not found:
        raise NotLocated("not_found")
    if len(found) > 1:
        raise NotLocated("ambiguous")  # twice, also as the same decoded name at another depth
    start = found[0]
    _, end = _DECODER.raw_decode(source, start)
    token = source[start:end]
    first_line = (line or 1) + source.count("\n", 0, start)
    return {"start_line": first_line, "end_line": first_line + token.count("\n"), "text": token}


def locate_jsonl(data, line, key):
    rows = lines(data)
    line = _index(line, "line")
    if line > len(rows):
        raise NotLocated("out_of_bounds")
    return _json_member(rows[line - 1], key, line=line)


def locate_json(data, key):
    return _json_member(_text(data), key)


_VOID = frozenset(  # elements with no subtree: they can neither open nor close a hidden one
    (
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    )
)


def _carries_hidden(attrs):
    """Whether an attribute of the element is ``hidden``.

    Its value does not matter: ``hidden="false"`` hides as well. HTMLParser is not the tokenizer
    of a browser and glues a character that follows straight after the name onto it, so a
    malformed ``<div hidden<>`` gives an attribute called ``hidden<``. A browser hides that
    element. So a name that is ``hidden`` followed by a character no attribute name is made of is
    taken as ``hidden`` too. A name such as ``hidden-note`` is another attribute.
    """
    for name, _value in attrs:
        head, _cut, tail = name.partition("hidden")
        if not head and not (tail and (tail[0].isalnum() or tail[0] in "_-")):
            return True
    return False


def _not_shown(tag, attrs):
    """Whether an element's subtree is not shown to a reader of the page.

    Decided from the markup only: a ``template``, a ``script`` or ``style``, or any element that
    carries a ``hidden`` attribute, whatever its value (``hidden="false"`` hides as well).
    Styles, ARIA attributes and class names are not read.
    """
    return tag in _SKIPPED or tag == "template" or _carries_hidden(attrs)


class _VisibleText(HTMLParser):
    """Text of an HTML snapshot that is shown, as the markup says. Nothing is executed or fetched.

    ``parts`` are the text pieces as the parser hands them over, each with the line and the
    character offset it starts at. A tag, an entity or a comment separates two pieces.

    ``hiding`` holds the names of the elements whose subtree is not shown, innermost last. An end
    tag closes the element it names when that element is open, and with it anything opened inside;
    an end tag that matches nothing open closes nothing. A void element has no subtree and is
    skipped. A self-closing form is read as what it is in HTML, a start tag: the element stays
    open until an end tag closes it. An element that is never closed hides to the end: refusing
    is the safe side. What follows the closing tag is shown, whether or not a child of the hidden
    element was left open.
    """

    def __init__(self, *, decode_entities):
        super().__init__(convert_charrefs=decode_entities)
        self.hiding = []
        self.parts = []  # (start_line, start_offset, text)

    def handle_starttag(self, tag, attrs):
        if tag not in _VOID and _not_shown(tag, attrs):
            self.hiding.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # `<template/>` opens a template in HTML

    def handle_endtag(self, tag):
        if tag in self.hiding:
            while self.hiding and self.hiding.pop() != tag:
                pass  # close what was opened inside it as well

    def handle_data(self, data):
        if not self.hiding and data.strip():
            line, offset = self.getpos()
            self.parts.append((line, offset, data))


def _parse(data, *, decode_entities):
    parser = _VisibleText(decode_entities=decode_entities)
    try:
        parser.feed(_text(data))
        parser.close()
    except NotLocated:
        raise
    except Exception:  # the parser reports malformed markup by raising
        raise NotLocated("malformed") from None
    return parser.parts


def html_fragments(data):
    """Visible text of an HTML snapshot, entities decoded, with the original line each piece starts on."""
    return [{"start_line": line, "text": text} for line, _offset, text in _parse(data, decode_entities=True)]


def locate_html(data, fragment):
    """A fragment of the visible text that occurs exactly once, on the line of its own characters.

    It must lie inside one piece of text as the original holds it: not across a line break, a tag
    or an entity. Through an entity the characters of the original are not the characters of the
    text, so such a fragment is refused rather than guessed.
    """
    if not isinstance(fragment, str) or not fragment.strip():
        raise NotLocated("invalid_fragment")
    if "\n" in fragment or "\r" in fragment:
        raise NotLocated("spans_lines")
    parts = _parse(data, decode_entities=False)
    places = []
    for line, offset, text in parts:
        places.extend((line, offset, text, at) for at in _positions(text, fragment))
    if not places:
        if any(fragment in text for _line, _offset, text in _parse(data, decode_entities=True)):
            raise NotLocated("entity_mapping")
        raise NotLocated("not_found")
    if len(places) > 1:
        raise NotLocated("ambiguous")
    line, offset, text, at = places[0]
    if "\n" in text[:at] or "\r" in text[:at]:
        raise NotLocated("spans_lines")  # the piece starts on an earlier line than the fragment
    return {"start_line": line, "end_line": line, "text": fragment}


def _positions(text, fragment):
    at = text.find(fragment)
    while at >= 0:
        yield at
        at = text.find(fragment, at + 1)


_LOCATORS = {
    "lines": lambda data, loc: locate_lines(data, loc.get("start_line"), loc.get("end_line")),
    "text": lambda data, loc: locate_text(data, loc.get("fragment")),
    "csv": lambda data, loc: locate_csv(data, loc.get("record"), loc.get("field")),
    "jsonl": lambda data, loc: locate_jsonl(data, loc.get("line"), loc.get("key")),
    "json": lambda data, loc: locate_json(data, loc.get("key")),
    "html": lambda data, loc: locate_html(data, loc.get("fragment")),
}


_FIELDS = {  # what each kind of locator names, its kind included
    "lines": frozenset(("kind", "start_line", "end_line")),
    "text": frozenset(("kind", "fragment")),
    "csv": frozenset(("kind", "record", "field")),
    "jsonl": frozenset(("kind", "line", "key")),
    "json": frozenset(("kind", "key")),
    "html": frozenset(("kind", "fragment")),
}


def locate(original, locator):
    """The original span a locator names: ``start_line``, ``end_line`` and its exact ``text``.

    A locator names the fields of its own kind and no other. One that also names a field of
    another kind (a JSON locator with a line, a CSV locator with a fragment) is refused, whatever
    the value of that field: it states a position that this locator does not locate, and a
    verified receipt must not keep it. A field that is missing keeps its own error code.
    """
    if not isinstance(locator, dict) or locator.get("kind") not in KINDS:
        raise NotLocated("invalid_locator")
    if set(locator) - _FIELDS[locator["kind"]]:
        raise NotLocated("invalid_locator")  # a field of another kind, or one no kind has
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
