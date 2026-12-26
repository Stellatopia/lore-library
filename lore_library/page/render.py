"""Pure HTML rendering of the pages (LL-L10a-1): Markdown to HTML, citation markers to links,
article links rewritten to page addresses, and the lines of a raw source with their numbers.

No files, no service and no model are read here: every function takes text and callbacks and
returns HTML text. ``markdown-it-py`` renders Markdown with HTML switched off, so an HTML tag an
article or an answer holds is shown as text.
"""

import html
import re

from markdown_it import MarkdownIt

from lore_library.citations import split_lines

MARKDOWN = MarkdownIt("default", {"html": False, "linkify": False, "typographer": False})
MARKER = re.compile(r"\[\^([^\]]+)\]")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]")
DEFINITION = re.compile(r"^\[\^[^\]]*\]:")
PAGE_HEADING = re.compile(r"## Page ([0-9]+)\s*$")
PLACEHOLDER = "\ue000{}\ue001"


def escape(value):
    """``value`` as text of HTML, in text and in an attribute."""
    return html.escape(str(value), quote=True)


def markdown_html(text):
    """``text`` as HTML, with every HTML tag it holds shown as text."""
    return MARKDOWN.render(text)


def _citation_html(key, citation_for):
    link = citation_for(key)
    if link is None:
        return None
    href, title = link
    return f'<a class="citation-marker" href="{escape(href)}" title="{escape(title)}">[^{escape(key)}]</a>'


def _wikilink_html(match, wikilink_for):
    target, label = match[1].strip(), match[2]
    name = label if label is not None and label.strip() else target
    href = wikilink_for(target, name)
    if href is None:
        return None
    return f'<a class="wikilink" href="{escape(href)}">{escape(name)}</a>'


def article_html(body, *, citation_for, wikilink_for, link_for):
    """The body of an article as HTML.

    ``citation_for(key)`` gives ``(href, title)`` of a marker or None; ``wikilink_for(slug, name)``
    gives the href of an inter-article link or None; ``link_for(href)`` gives the rewritten href of
    a Markdown link or None to keep it. The definition lines of footnotes are left out: the table of
    citations is made by the page. Markers and links inside code are not touched.
    """
    text = "\n".join(line for line in body.split("\n") if not DEFINITION.match(line))
    tokens = MARKDOWN.parse(text, {})
    replacements = []

    def placeholder(rendered):
        replacements.append(rendered)
        return PLACEHOLDER.format(len(replacements) - 1)

    def marker(match):
        rendered = _citation_html(match[1], citation_for)
        return match[0] if rendered is None else placeholder(rendered)

    def wikilink(match):
        rendered = _wikilink_html(match, wikilink_for)
        return match[0] if rendered is None else placeholder(rendered)

    for token in tokens:
        if token.type != "inline" or not token.children:
            continue
        for child in token.children:
            if child.type == "text":
                child.content = MARKER.sub(marker, child.content)
                child.content = WIKILINK.sub(wikilink, child.content)
            elif child.type == "link_open":
                href = child.attrGet("href")
                rewritten = link_for(href) if href else None
                if rewritten is not None:
                    child.attrSet("href", rewritten)
    rendered = MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})
    for index, value in enumerate(replacements):
        rendered = rendered.replace(PLACEHOLDER.format(index), value)
    return rendered


def marked_text(text, start, end):
    """Escape the original, marking only this occurrence (zero-based, half-open)."""
    if not 0 <= start < end <= len(text):
        return escape(text)
    return f"{escape(text[:start])}<mark>{escape(text[start:end])}</mark>{escape(text[end:])}"


def source_body_html(body, *, line_offset=0, highlight=None, columns=None):
    """The lines of a source body as HTML: one line of HTML per body line, each with the line an
    editor shows and an anchor ``id="L<n>"``, the highlight class on the lines of ``highlight`` (a
    range of body lines, counted from 1), and a ``## Page N`` line of a PDF as a separator."""
    parts = []
    for number, text in enumerate(split_lines(body), start=1):
        file_line = number + line_offset
        highlighted = highlight is not None and highlight[0] <= number <= highlight[1]
        classes = "source-line" + (" highlight" if highlighted else "")
        page = PAGE_HEADING.fullmatch(text)
        if page:
            parts.append(
                f'<div class="{classes} source-page" id="L{file_line}">'
                f'<span class="line-no">{file_line}</span>'
                f'<span class="page-label">第 {int(page[1])} 页</span></div>'
            )
        else:
            # #524 uses one-based, half-open columns for repeated names on one line.
            if columns and highlight == (number, number):
                content = marked_text(text, columns[0] - 1, columns[1] - 1)
            else:
                content = escape(text)
            parts.append(
                f'<div class="{classes}" id="L{file_line}">'
                f'<span class="line-no">{file_line}</span>'
                f'<span class="line-text">{content}</span></div>'
            )
    return "\n".join(parts)
