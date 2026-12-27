"""The lines of a raw source (LL-L2d-2): a raw file as the checking of citations reads it, and the
few lines of one that a caller asked for.

Pure computation on bytes that were read elsewhere: no files, no database, no service, no model.
Reading the bytes and the position map of a PDF is ``DiskLibrary.read_source``; the routes of the
``files`` storage call that and then the two functions of this module. Retrieval, asking and the
network of issues read lines the same way.

A ``Line`` gives a line its numbers: ``line``, counted in the body from 1; ``file_line``, the
line an editor shows, which is the line of the body plus the front matter and the empty line after
it; ``page``, the page of a PDF the position map names, ``None`` for a source without pages;
``source_line``, the line of the original HTML source, ``None`` for other sources; and ``text``,
the line as it is.
"""

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from lore_library import frontmatter
from lore_library.citations import HEADING, RawSource, split_lines
from lore_library.frontmatter import FrontmatterError
from lore_library.sources import count_lines


class SourceFileError(Exception):
    """The bytes are not a raw file this module can read: the front matter cannot be read, or the
    line count it recorded is not the count of the body as it is now. The message names the file."""


@dataclass(frozen=True)
class Line:
    line: int  # counted in the body, from 1
    file_line: int  # the line an editor shows: the line of the body plus the front matter
    page: int | None  # the page of a PDF; None for a source without pages
    text: str
    source_line: int | None = None  # the line of the original HTML source; None otherwise


class PageMap(Mapping):
    """The page of every body line of one PDF, from the ``page_starts`` of its position map: the
    last page whose first line is not after the line. Lines outside the body have none."""

    def __init__(self, starts, last_line):
        self._starts = tuple(starts)
        self._last = last_line

    def __getitem__(self, line):
        if not isinstance(line, int) or isinstance(line, bool) or not 1 <= line <= self._last:
            raise KeyError(line)
        return bisect_right(self._starts, line)

    def __iter__(self):
        return iter(range(1, self._last + 1))

    def __len__(self):
        return self._last

    @property
    def starts(self):
        """The first line of every page, as the position map recorded them."""
        return self._starts


def textless_pages_of(fields):
    """The page numbers of ``textless_pages`` in a front matter; a malformed field or entry is
    skipped rather than failing the read."""
    value = fields.get("textless_pages", [])
    if not isinstance(value, list):
        return []
    return sorted(page for item in value if (page := page_number(item)) is not None)


def page_number(item):
    if isinstance(item, bool):
        return None
    try:
        return int(item)
    except (TypeError, ValueError):
        return None


def make_raw_source(
    path: str,
    data: bytes,
    pages: Mapping[int, int] | None = None,
    page_starts: tuple[int, ...] | None = None,
    source_lines: tuple[int | None, ...] | None = None,
) -> RawSource:
    """The raw file at ``path``, whose bytes are ``data``, as ``citations`` checks it.

    ``pages`` is the position map of a PDF, a body line to its page; a source without pages takes
    none. ``source_lines`` is the position map of an HTML source: the line of the original source
    of each body line, by body line from 1. The line an editor shows is counted from the front
    matter and the empty line after it. A file that recorded no digest of its body is checked
    without rule 5, and one that recorded no line count is counted as it is: what llm-wiki or a hand
    stored without the ``lore_`` fields.

    Raises ``SourceFileError`` when the front matter cannot be read, or when the line count it
    recorded is not the count of the body as it is on disk now.
    """
    try:
        text = data.decode("utf-8")
        head, body = frontmatter.split(text)
        fields = frontmatter.load(head)
    except (AttributeError, UnicodeDecodeError, FrontmatterError):
        raise SourceFileError(path) from None
    counted = count_lines(body.encode("utf-8"))
    recorded = fields.get("lore_line_count")
    if recorded is not None and str(recorded) != str(counted):
        raise SourceFileError(f"{path}: lore_line_count says {recorded}, the body has {counted} lines")
    digest = fields.get("lore_body_sha256")
    page_of_line = (lambda line: pages.get(line)) if pages is not None else None  # noqa: E731 - what a lambda is for
    if source_lines is not None:

        def source_line_of_line(line):
            return source_lines[line - 1] if 1 <= line <= len(source_lines) else None
    else:
        source_line_of_line = None
    return RawSource(
        path,
        body,
        digest if isinstance(digest, str) else None,
        fields.get("lore_status", "current"),
        fields.get("title", ""),
        text.count("\n", 0, len(text) - len(body)),
        page_of_line,
        tuple(page_starts) if page_starts is not None else None,
        source_line_of_line,
        textless_pages=tuple(textless_pages_of(fields)) if page_starts else (),
    )


def _check_range(start_line: int, end_line: int, count: int) -> None:
    if not isinstance(start_line, int) or not isinstance(end_line, int):
        raise ValueError("the lines of a range are integers")
    if isinstance(start_line, bool) or isinstance(end_line, bool):
        raise ValueError("the lines of a range are integers")
    if not 1 <= start_line <= end_line <= count:
        raise ValueError(f"lines {start_line}-{end_line} are not within the {count} lines")


def read_lines(source: RawSource, start_line: int, end_line: int) -> list[Line]:
    """Lines ``start_line`` to ``end_line`` of the body of ``source``, counted from 1.

    A range that is not within the body raises ``ValueError``: the caller answers 422.
    """
    lines = split_lines(source.body)
    _check_range(start_line, end_line, len(lines))
    return [
        Line(
            number,
            number + source.line_offset,
            source.page_of_line(number) if source.page_of_line is not None else None,
            lines[number - 1],
            source.source_line_of_line(number) if source.source_line_of_line is not None else None,
        )
        for number in range(start_line, end_line + 1)
    ]


def page_around(source: RawSource, start_line: int, end_line: int, context_pages: int):
    """The pages around a range of lines: ``(page, first_page, last_page, first_line, last_line)``,
    or ``None`` when the source has no pages.

    ``page`` is the page ``start_line`` is on, ``first_page`` and ``last_page`` that page and
    ``context_pages`` pages on both sides of the range, kept within the pages there are. The lines
    run from the first line of ``first_page`` to the last line of ``last_page``, which is the last
    line of the body when ``last_page`` is the last page.
    """
    starts = source.page_starts
    if starts is None:
        return None
    pages = len(starts)
    page = bisect_right(starts, start_line)
    first_page = max(1, page - context_pages)
    last_page = min(pages, bisect_right(starts, end_line) + context_pages)
    first_line = starts[first_page - 1]
    last_line = starts[last_page] - 1 if last_page < pages else len(split_lines(source.body))
    return page, first_page, last_page, first_line, last_line


@dataclass(frozen=True)
class ReadingRange:
    start_line: int
    end_line: int
    text: str  # exactly what is charged to the budget, including the final LF


@dataclass(frozen=True)
class ReadingGap:
    start_line: int
    end_line: int
    page: int | None
    reason: str


def numbered_line(number: int, text: str) -> str:
    return f"L{number}|{text}\n"


def _check_budget(budget: int) -> None:
    if type(budget) is not int or budget <= 0:
        raise ValueError("budget must be a positive integer")


def show_ranges(source: RawSource, ranges: Iterable[tuple[int, int]], budget: int) -> str:
    """Show selected lines and any explicitly supplied table headers once, in body order.

    A header can be separate from the rows. Never fill the space between ranges or infer columns.
    """
    _check_budget(budget)
    lines = split_lines(source.body) if source.body else ()
    shown = []
    last = used = 0
    for first, end in sorted(ranges):
        _check_range(first, end, len(lines))
        for number in range(max(first, last + 1), end + 1):
            text = numbered_line(number, lines[number - 1])
            used += len(text)
            if used > budget:
                raise ValueError("shown lines exceed the budget")
            shown.append(text)
        last = max(last, end)
    return "".join(shown)


def reading_ranges(source: RawSource, budget: int) -> tuple[list[ReadingRange], list[ReadingGap]]:
    """Partition one body into inclusive ranges and explicit gaps, in original line numbers.

    Only back up to a heading or page boundary when the next line would overflow. A PDF page
    marker is a page boundary, not a chapter. A gap always ends the current range.
    """
    _check_budget(budget)
    if not source.body:
        return [], []
    count = count_lines(source.body.encode("utf-8"))
    lines = read_lines(source, 1, count)
    shown = [numbered_line(line.line, line.text) for line in lines]
    starts = source.page_starts or ()
    pages = set(starts)
    if starts and starts[0] != 1:
        raise ValueError("invalid page starts")
    textless = set(source.textless_pages)
    missing = {}
    for page, first in enumerate(starts, 1):
        stop = starts[page] if page < len(starts) else count + 1
        if not first < stop <= count + 1:
            raise ValueError("invalid page starts")
        # The placeholder can also occur verbatim in readable text. Only the recorded pages count.
        if page in textless:
            missing[first] = ReadingGap(first, stop - 1, page, "textless_page")

    ranges, gaps = [], []
    first = 1
    while first <= count:
        gap = missing.get(first)
        if gap is None and len(shown[first - 1]) > budget:
            page = bisect_right(starts, first) if starts else lines[first - 1].page
            gap = ReadingGap(first, first, page, "line_too_long")
        if gap is not None:
            gaps.append(gap)
            first = gap.end_line + 1
            continue

        used = 0
        heading = page_start = None
        end = first
        while end <= count and end not in missing:
            size = len(shown[end - 1])
            if used + size > budget:
                end = heading or page_start or end
                break
            if end > first:
                if end in pages:
                    page_start = end
                elif HEADING.fullmatch(lines[end - 1].text.rstrip()):
                    heading = end
            used += size
            end += 1
        ranges.append(ReadingRange(first, end - 1, "".join(shown[first - 1 : end - 1])))
        first = end
    return ranges, gaps
