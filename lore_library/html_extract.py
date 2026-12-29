"""HTML text extraction: the readable body of one HTML file and the source line of every body line.

Pure computation on bytes: no storage, no database, no service, no model. Writing the result into a
library (the original, the raw file, the position map) belongs to the ingest route in ``files_api``.

The body keeps the structure of the page as Markdown-like text: headings become ``#`` lines, lists
keep their items, tables become one ``| cell | cell |`` line per row, and paragraphs are separated
by an empty line. Text inside ``script``, ``style``, ``head`` and similar non-visible elements is
left out. Each body line is mapped to the line of the HTML source that holds its first text; an
empty body line has no source line. The body does not end with a line break.

A file without any known HTML element is refused as ``not-html``; an HTML page without visible text
(or one whose text lies only in script/style/head) is refused as ``empty``.
"""

import platform
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser

TOOL = f"html.parser (Python {platform.python_version()})"

VOID = {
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
}
SKIP = {"head", "title", "script", "style", "noscript", "template", "svg", "canvas", "iframe", "object"}
INLINE = {
    "a",
    "abbr",
    "b",
    "bdi",
    "bdo",
    "br",
    "button",
    "cite",
    "code",
    "data",
    "del",
    "dfn",
    "em",
    "i",
    "img",
    "input",
    "ins",
    "kbd",
    "label",
    "mark",
    "meter",
    "output",
    "progress",
    "q",
    "rp",
    "rt",
    "ruby",
    "s",
    "samp",
    "select",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "textarea",
    "time",
    "u",
    "var",
    "wbr",
}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
BLOCK_CLOSES_P = {
    "address",
    "article",
    "aside",
    "blockquote",
    "details",
    "div",
    "dl",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hgroup",
    "hr",
    "main",
    "menu",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "ul",
}
HTML_TAGS = (
    INLINE
    | BLOCK_CLOSES_P
    | VOID
    | SKIP
    | {
        "body",
        "caption",
        "colgroup",
        "dd",
        "dt",
        "html",
        "li",
        "legend",
        "optgroup",
        "option",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
    }
)


@dataclass(frozen=True)
class ExtractedHtml:
    text: str  # the body
    source_lines: tuple[int | None, ...]  # the line of the HTML source of each body line
    tool: str


class HtmlRejected(Exception):
    """The whole file is refused. ``reason`` is stable; ``detail`` is for people and never quotes
    the file."""

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


@dataclass
class _Node:
    tag: str | None  # None for a text node
    text: str = ""
    attrs: dict[str, str] = field(default_factory=dict)
    line: int = 1
    children: list["_Node"] = field(default_factory=list)


class _Tree(HTMLParser):
    """Builds a small tree of elements and text, with the line each one starts on."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node(None)
        self.stack = [self.root]
        self.saw_html = False

    def handle_decl(self, decl):
        if decl.strip().lower().startswith("doctype html"):
            self.saw_html = True

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in HTML_TAGS:
            self.saw_html = True
        self._implicit_close(tag)
        node = _Node(tag, attrs={name.lower(): value or "" for name, value in attrs}, line=self.getpos()[0])
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag in HTML_TAGS:
            self.saw_html = True
        node = _Node(tag, attrs={name.lower(): value or "" for name, value in attrs}, line=self.getpos()[0])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in VOID:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(_Node(None, text=data, line=self.getpos()[0]))

    def _implicit_close(self, tag):
        def top():
            return self.stack[-1].tag

        if tag == "li":
            while top() in ("p", "li"):
                self.stack.pop()
        if tag in ("dt", "dd"):
            while top() in ("p", "dt", "dd"):
                self.stack.pop()
        if tag in ("td", "th"):
            while top() in ("td", "th"):
                self.stack.pop()
        if tag == "tr":
            while top() in ("tr", "td", "th"):
                self.stack.pop()
        if tag in ("thead", "tbody", "tfoot"):
            while top() in ("thead", "tbody", "tfoot", "tr", "td", "th"):
                self.stack.pop()
        if tag in BLOCK_CLOSES_P:
            while top() == "p":
                self.stack.pop()
        if tag == "option":
            while top() == "option":
                self.stack.pop()


@dataclass(frozen=True)
class _Line:
    text: str
    source_line: int | None


def _clean_controls(text):
    """Control characters other than line breaks and tabs become one space each."""
    return "".join(
        " " if unicodedata.category(char) == "Cc" and char not in "\n\r\t" else char for char in text
    )


def _normalize(text):
    """Line breaks and runs of white space become one space."""
    cleaned = _clean_controls(text).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\s+", " ", cleaned)


def _segments(nodes):
    """The text and line breaks under ``nodes``, in order, skipping non-visible elements."""
    for node in nodes:
        if node.tag is None:
            yield ("text", node.text, node.line)
        elif node.tag in SKIP:
            continue
        elif node.tag == "br":
            yield ("br", "", node.line)
        else:
            yield from _segments(node.children)


def _inline_lines(nodes):
    """The readable inline text under ``nodes`` as ``(text, source_line)`` pairs, split at ``br``."""
    result = []
    parts = []
    line_no = None
    pending_space = False

    def flush():
        nonlocal parts, line_no, pending_space
        text = "".join(parts).strip()
        if text:
            result.append((text, line_no))
        parts = []
        line_no = None
        pending_space = False

    for kind, raw, line in _segments(nodes):
        if kind == "br":
            flush()
            continue
        cleaned = _clean_controls(raw)
        if not cleaned:
            continue
        collapsed = _normalize(cleaned)
        if not collapsed.strip(" "):
            if parts:
                pending_space = True
            continue
        whitespace = next(index for index, char in enumerate(cleaned) if not char.isspace())
        first_line = line + cleaned[:whitespace].count("\n")
        if line_no is None:
            line_no = first_line
        leading = collapsed.startswith(" ")
        trailing = collapsed.endswith(" ")
        content = collapsed.strip(" ")
        if not content:
            if parts:
                pending_space = True
            continue
        if parts and (pending_space or leading):
            parts.append(" ")
        pending_space = False
        parts.append(content)
        if trailing:
            pending_space = True
    flush()
    return result


class _Renderer:
    def __init__(self):
        self.lines: list[_Line] = []

    def render(self, root):
        self._walk(root.children)
        while self.lines and not self.lines[0].text:
            self.lines.pop(0)
        while self.lines and not self.lines[-1].text:
            self.lines.pop()
        return self.lines

    def _sep(self):
        if self.lines and self.lines[-1].text:
            self.lines.append(_Line("", None))

    def _walk(self, nodes):
        inline = []

        def flush():
            nonlocal inline
            lines = _inline_lines(inline)
            if lines:
                self._sep()
                self.lines.extend(_Line(text, line) for text, line in lines)
            inline = []

        for node in nodes:
            if node.tag is None or node.tag in INLINE:
                inline.append(node)
            elif node.tag in SKIP:
                continue
            else:
                flush()
                self._block(node)
        flush()

    def _block(self, node):
        tag = node.tag
        if tag in HEADINGS:
            lines = _inline_lines(node.children)
            if not lines:
                return
            self._sep()
            text = f"{'#' * HEADINGS[tag]} {' '.join(part for part, _ in lines)}"
            self.lines.append(_Line(text, lines[0][1]))
        elif tag == "p":
            lines = _inline_lines(node.children)
            if not lines:
                return
            self._sep()
            self.lines.extend(_Line(text, line) for text, line in lines)
        elif tag == "pre":
            self._pre(node)
        elif tag in ("ul", "ol"):
            self._list(node, 0)
        elif tag == "table":
            self._table(node)
        elif tag in ("dt", "dd"):
            lines = _inline_lines(node.children)
            if lines:
                self._sep()
                self.lines.extend(_Line(text, line) for text, line in lines)
        else:
            self._walk(node.children)

    def _pre(self, node):
        parts = []

        def collect(nodes):
            for child in nodes:
                if child.tag is None:
                    parts.append(_clean_controls(child.text))
                elif child.tag in SKIP:
                    continue
                elif child.tag == "br":
                    parts.append("\n")
                else:
                    collect(child.children)

        collect(node.children)
        raw = "".join(parts).replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
        lines = raw.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            return
        self._sep()
        base = node.line
        for index, text in enumerate(lines):
            self.lines.append(_Line(text.rstrip(), base + index if text.strip() else None))

    def _list(self, node, depth):
        ordered = node.tag == "ol"
        number = 1
        start = node.attrs.get("start", "")
        if ordered and start.isdigit():
            number = int(start)
        if depth == 0:
            self._sep()
        for child in node.children:
            if child.tag in ("ul", "ol"):
                self._list(child, depth + 1)
            elif child.tag == "li":
                self._item(child, depth, ordered, number)
                if ordered:
                    number += 1
            elif child.tag is None:
                lines = _inline_lines([child])
                if lines:
                    text, line = lines[0]
                    indent = "  " * depth
                    self.lines.append(_Line(f"{indent}{text}", line))
            elif child.tag not in SKIP:
                self._block(child)

    def _item(self, node, depth, ordered, number):
        nested = [child for child in node.children if child.tag in ("ul", "ol")]
        own = [child for child in node.children if child.tag not in ("ul", "ol")]
        lines = _inline_lines(own)
        indent = "  " * depth
        marker = f"{indent}{number}. " if ordered else f"{indent}- "
        if lines:
            first, first_line = lines[0]
            self.lines.append(_Line(marker + first, first_line))
            for text, line in lines[1:]:
                self.lines.append(_Line(f"{indent}  {text}", line))
        for child in nested:
            self._list(child, depth + 1)

    def _table(self, node):
        caption = next((child for child in node.children if child.tag == "caption"), None)
        rows = []

        def collect(children):
            for child in children:
                if child.tag == "tr":
                    rows.append(child)
                elif child.tag in ("thead", "tbody", "tfoot"):
                    collect(child.children)

        collect(node.children)
        rendered = []
        header = False
        width = 0
        for row in rows:
            cells = [cell for cell in row.children if cell.tag in ("td", "th")]
            if not cells:
                continue
            texts, lines = [], []
            for cell in cells:
                parts = _inline_lines(cell.children)
                text = " ".join(part for part, _ in parts).replace("|", "\\|")
                texts.append(text)
                lines.append(parts[0][1] if parts else cell.line)
            line = next((value for value in lines if value is not None), row.line)
            rendered.append((texts, line))
            if len(rendered) == 1 and any(cell.tag == "th" for cell in cells):
                header = True
                width = len(cells)
        if caption is not None:
            cap_lines = _inline_lines([caption])
            if cap_lines:
                self._sep()
                self.lines.append(_Line(cap_lines[0][0], cap_lines[0][1]))
                caption_done = True
            else:
                caption_done = False
        else:
            caption_done = False
        if not rendered:
            return
        if not caption_done:
            self._sep()
        for index, (texts, line) in enumerate(rendered):
            self.lines.append(_Line("| " + " | ".join(texts) + " |", line))
            if index == 0 and header:
                self.lines.append(_Line("| " + " | ".join("---" for _ in range(width)) + " |", line))


def extract_html(data: bytes) -> ExtractedHtml:
    """Extract the readable body of one HTML file, or raise HtmlRejected.

    Reasons: ``invalid-encoding`` (not UTF-8), ``not-html`` (no known HTML element), ``empty`` (no
    visible text) and ``parser-error`` (the standard parser raised).
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise HtmlRejected("invalid-encoding", "the file is not UTF-8") from None
    parser = _Tree()
    try:
        parser.feed(text)
        parser.close()
    except Exception as exc:
        raise HtmlRejected(
            "parser-error", f"html.parser could not read the file ({type(exc).__name__})"
        ) from exc
    if not parser.saw_html:
        raise HtmlRejected("not-html", "the file holds no HTML element")
    lines = _Renderer().render(parser.root)
    if not lines:
        raise HtmlRejected("empty", "the HTML page holds no text")
    body = "\n".join(line.text for line in lines)
    return ExtractedHtml(body, tuple(line.source_line for line in lines), TOOL)
