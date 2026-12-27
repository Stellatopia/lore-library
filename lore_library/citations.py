"""Citations of a Wiki article (LL-L4c): every source named in an article is checked against lines
of the original.

Pure computation on text that was read elsewhere: no files, no database, no service, no model.
Writing articles is LL-L4b-2, the layout of the raw files is LL-L2c-1, and the HTTP endpoints that
call this module are LL-L2d-2.

A citation is a footnote. The body of the article marks the place with ``[^k1]``, and one line after
the body defines it::

    [^k1]: "<quote>" — [<title>](<path from the article to the raw file>#L<first line>)

``#L3`` names one line and ``#L120-L126`` a range. Lines are counted in the body of the raw file,
which is everything after its front matter, by ``split_lines``. The path is written between ``<``
and ``>`` when it holds a space or a parenthesis.

A citation that is not written this way raises ``CitationError`` before anything is checked. A
citation that is written correctly is checked against the rules below, in this order, and stops at
the first one it fails::

    1  invalid_line_range         the lines are positive integers, first not after last
    2  source_not_found           the raw file exists
    3  line_range_out_of_bounds   the range lies within the body
    4  range_too_large            the range is at most MAX_CITATION_LINES lines
    5  content_hash_mismatch      the body of the raw file is the body that was stored
    6  quote_too_short            the quote has MIN_QUOTE_CHARS characters once normalized
    7  quote_not_found            the quote occurs in the cited lines
    8  lines_not_shown            only when compiling: the cited lines were shown to the model

Rule 8 is what stops a model from citing lines it did not see in this run.

Once every citation is checked, the article is checked as a whole: the footnotes of the body and
the definitions are the same keys (``citation_key_mismatch``), there is at least one citation
(``no_citations``), the ``sources`` field of the front matter names the cited files and no others
(``sources_mismatch``), and the links under ``## Sources`` name the same files
(``sources_section_mismatch``).

A source that expired or was replaced can still be cited: it is checked the same way, and whoever
reads the result picks by ``RawSource.status``.
"""

import hashlib
import posixpath
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from lore_library import frontmatter

MAX_CITATION_LINES = 50  # the first and the last line count
MIN_QUOTE_CHARS = 6

KEY = re.compile(r"k[0-9]+")
DEFINITION = re.compile(
    r'\[\^(?P<key>[^\]]*)\]: "(?P<quote>[^"]*)"'
    r" — \[(?P<title>[^\]]*)\]\((?:<(?P<enclosed>[^>]*)>|(?P<bare>[^()\s]+))\)$"
)
DEFINITION_START = re.compile(r"\[\^([^\]]*)\]:")
MARKER = re.compile(r"\[\^([^\]]*)\]")
LINES = re.compile(r"L([0-9]+)(?:-L([0-9]+))?")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")
HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
LINK = re.compile(r"\]\((?:<([^>]*)>|([^()\s]+))\)")
SEE_ALSO = "See Also"
SOURCES = "Sources"
RAW = "raw/"
DASH = " — "

_REMOVED = str.maketrans("", "", "*_`~<>")
_QUOTES = str.maketrans("“”„‘’‚", "\"\"\"'''")


class CitationError(ValueError):
    """A citation, a footnote or a path is not written the way this module reads it. ``code`` is
    always ``invalid_citation``; ``key`` names the citation, or is None when there is none."""

    code = "invalid_citation"

    def __init__(self, detail: str, key: str | None = None):
        self.detail = detail
        self.key = key
        super().__init__(f"{self.code}: {detail}")


@dataclass(frozen=True)
class RawSource:
    path: str  # raw/articles/2026-12-20-attendance.md
    body: str  # the body: everything after the front matter, as it is
    body_sha256: str | None  # as recorded when the source was stored; None when it was not recorded
    status: str  # current, superseded, expired
    title: str = ""
    line_offset: int = 0  # the line in the editor is the line of the body plus this
    page_of_line: Callable[[int], int | None] | None = None
    page_starts: tuple[int, ...] | None = None  # of a PDF: the first line of every page
    source_line_of_line: Callable[[int], int | None] | None = None  # of an HTML source
    textless_pages: tuple[int, ...] = ()  # PDF pages recorded as having no extractable text


@dataclass(frozen=True)
class Citation:
    key: str  # k1
    path: str  # relative to the library
    start_line: int
    end_line: int
    quote: str  # one line, without a double quote


@dataclass(frozen=True)
class QuoteLocation:
    """Where a quote that failed rule 7 is found in the body of its source, by the same
    normalization: the body lines its pieces lie on, from 1, in order, and whether those pieces
    are one continuous passage."""

    lines: tuple[int, ...]
    contiguous: bool


@dataclass(frozen=True)
class Check:
    citation: Citation
    ok: bool
    code: str | None  # when not ok, one of the rules above; None when ok
    detail: str = ""  # one English sentence, without anything from the source
    file_line_start: int | None = None  # the four below are given only when ok
    file_line_end: int | None = None
    page: int | None = None  # None when the source has no pages
    source_line: int | None = None  # the line of the original HTML source; None otherwise


@dataclass(frozen=True)
class ArticleError:
    code: str  # one of the four checks of the article as a whole
    key: str | None
    detail: str = ""


@dataclass(frozen=True)
class Article:
    dir: str  # topics/finance/references
    frontmatter: dict[str, frontmatter.Value]  # as frontmatter.load gives it
    body: str  # everything after the front matter, as it is
    citations: tuple[Citation, ...]  # the definitions, by the number in the key
    body_start_line: int  # the line of the first line of the body in the file of the article
    markers: tuple[tuple[int, str], ...]  # every [^k] of the body: (line of the file, key), as they come
    see_also: tuple[str, ...]  # the slugs under See Also, as they come
    sources_section: tuple[str, ...]  # the paths under ## Sources, relative to the library, as they come


@dataclass(frozen=True)
class ArticleCheck:
    ok: bool  # every check passed and errors is empty
    checks: tuple[Check, ...]
    errors: tuple[ArticleError, ...]


def normalize(text: str) -> str:
    """``text`` prepared for comparing a quote with the lines of a source.

    Applied to both, it lets a quote differ in line breaks, spaces, the markup characters ``* _ ` ~
    < >`` and in quotes written straight or curly. Digits and letters must still be the same.
    """
    text = unicodedata.normalize("NFKC", text)
    text = "".join(char for char in text if not char.isspace())
    return text.translate(_REMOVED).translate(_QUOTES)


def split_lines(body: str) -> tuple[str, ...]:
    """The lines of a body, split at LF. A line break at the end does not start another line.

    This is the only place where lines are counted. The first item is line 1.
    """
    lines = body.split("\n")
    return tuple(lines[:-1]) if body.endswith("\n") else tuple(lines)


def clean_quote(text: str) -> str:
    """A quote on one line: line breaks and runs of spaces become one space, nothing is left at the
    ends, and a double quote becomes ``”``."""
    return " ".join(text.split()).replace('"', "”")


def resolve_path(path: str, article_dir: str) -> str:
    """The path of a raw file, relative to the library.

    A path that starts with ``raw/`` is relative to the library already. Any other path is relative
    to the directory of the article. ``..`` is resolved first. The result must be a file below
    ``raw/`` of this library, or ``CitationError`` is raised.
    """
    if not isinstance(path, str):
        raise CitationError("a path is not a string")
    if path.startswith(RAW):
        resolved = posixpath.normpath(path)
    else:
        resolved = posixpath.normpath(posixpath.join(article_dir or ".", path))
    if not (resolved.startswith(RAW) and len(resolved) > len(RAW)):
        raise CitationError(f"{path!r} does not name a file below {RAW} of this library")
    return resolved


def make_citation(
    key: str, path: str, start_line: int, end_line: int, quote: str, article_dir: str
) -> Citation:
    """The citation for one item of the list a model hands back.

    Raises ``CitationError`` when the key is not ``k`` and digits, when a line is not an integer,
    or when the path does not lead below ``raw/`` (``resolve_path``). The quote is cleaned with
    ``clean_quote``. Whether the first line is before the last is left to rule 1 of the check.
    """
    if not isinstance(key, str):
        raise CitationError("the key of a citation is text")
    key = _key(key)
    if not (_is_integer(start_line) and _is_integer(end_line)):
        raise CitationError("the lines of a citation are integers", key)
    if not isinstance(quote, str):
        raise CitationError("the quote of a citation is text", key)
    return Citation(key, _path_of(path, article_dir, key), start_line, end_line, clean_quote(quote))


def footnote_keys(body: str) -> tuple[str, ...]:
    """Every key of a footnote marker in the body of an article, in order, read by the same rules
    as ``parse_article``: code blocks, inline code, headings and footnote definitions say none. A
    key of another form is given as it is."""
    keys: list[str] = []
    fence: tuple[str, int] | None = None
    for line in split_lines(body):
        line = line.rstrip()
        inside = fence is not None
        fence = _fence(fence, line)
        if inside or fence is not None:
            continue
        if HEADING.fullmatch(line) or DEFINITION_START.match(line):
            continue
        keys += [match[1] for match in MARKER.finditer(_outside_code(line))]
    return tuple(keys)


def parse_article(text: str, article_dir: str) -> Article:
    """Everything this module reads in the file of an article.

    Line numbers are those of the file of the article, the first line being 1 and the front matter
    counted: the same numbers an editor, Git or QMD gives. The line of the body is that number
    minus ``body_start_line`` plus 1. Fenced code blocks (three backticks or three tildes) and
    inline code (between backticks) are left out: a marker in one is not read.

    Before a line is read, the white space at its end is taken off, so that a hand edit does not
    make the whole file unreadable.

    Raises ``CitationError`` when a footnote definition does not have the fixed form, when the body
    holds ``[^…]`` with a key that is not ``k`` and digits, or when a path does not lead below
    ``raw/``. Raises ``FrontmatterError`` when the front matter cannot be read.
    """
    head, body = frontmatter.split(text)
    body_start_line = text.count("\n", 0, len(text) - len(body)) + 1
    citations: list[Citation] = []
    markers: list[tuple[int, str]] = []
    see_also: list[str] = []
    sources: list[str] = []
    fence: tuple[str, int] | None = None  # the character and the length of the fence that is open
    section = None
    for number, line in enumerate(split_lines(body), start=body_start_line):
        line = line.rstrip()
        inside = fence is not None
        fence = _fence(fence, line)
        if inside or fence is not None:
            continue
        heading = HEADING.fullmatch(line)
        if heading:
            section = (heading[2] or "").strip() if len(heading[1]) == 2 else None
            continue
        definition = DEFINITION_START.match(line)
        if definition:
            citations.append(_definition(line, _key(definition[1]), article_dir))
            continue
        markers += [(number, _key(match[1])) for match in MARKER.finditer(_outside_code(line))]
        if section == SEE_ALSO:
            see_also += [match[1].strip() for match in WIKILINK.finditer(line)]
        elif section == SOURCES:
            sources += [resolve_path(_target(match), article_dir) for match in LINK.finditer(line)]
    citations.sort(key=lambda citation: int(citation.key[1:]))
    return Article(
        article_dir,
        frontmatter.load(head),
        body,
        tuple(citations),
        body_start_line,
        tuple(markers),
        tuple(see_also),
        tuple(sources),
    )


def render_definition(citation: Citation, title: str, article_dir: str) -> str:
    """The one line that defines ``citation`` in the file of an article.

    Raises ``CitationError`` when the quote holds a double quote or a line break: written out, it
    would not read back as the same quote.
    """
    quote = citation.quote
    if not isinstance(quote, str) or '"' in quote or "\n" in quote:
        raise CitationError("the quote of a definition is one line without double quotes", citation.key)
    target = f"{posixpath.relpath(citation.path, article_dir or '.')}#L{citation.start_line}"
    if citation.end_line != citation.start_line:
        target += f"-L{citation.end_line}"
    if any(character in target for character in " ()"):
        target = f"<{target}>"
    name = title.replace("[", "［").replace("]", "］")
    return f'[^{citation.key}]: "{quote}"{DASH}[{name}]({target})'


def check_citation(
    citation: Citation, source: RawSource | None, *, shown: tuple[tuple[int, int], ...] | None = None
) -> Check:
    """Check one citation against its source, by the eight rules in order.

    ``source`` is None when the raw file is not there: that is rule 2. When ``shown`` is not None,
    rule 8 is checked as well: the cited lines must lie wholly inside one of its ranges.

    Raises ``CitationError`` when ``source`` is a file other than the one the citation names.
    """
    if source is not None and source.path != citation.path:
        raise CitationError("the source is not the file the citation names", citation.key)
    failure = _failure(citation, source, shown)
    if failure is not None:
        return Check(citation, False, *failure)
    page = source.page_of_line(citation.start_line) if source.page_of_line is not None else None
    source_line = (
        source.source_line_of_line(citation.start_line) if source.source_line_of_line is not None else None
    )
    return Check(
        citation,
        True,
        None,
        "",
        citation.start_line + source.line_offset,
        citation.end_line + source.line_offset,
        page,
        source_line,
    )


def verify_article(
    article: Article,
    load: Callable[[str], RawSource | None],
    *,
    shown: Mapping[str, tuple[tuple[int, int], ...]] | None = None,
) -> ArticleCheck:
    """Check every citation of an article, then the article as a whole.

    ``load`` gives the source of a path relative to the library, or None when the file is not
    there: that is rule 2. ``shown`` gives, for each path relative to the library, the ranges of
    lines the model was shown in this run; a path it does not name counts as shown not at all.
    """
    checks = tuple(
        check_citation(
            citation,
            load(citation.path),
            shown=shown.get(citation.path, ()) if shown is not None else None,
        )
        for citation in article.citations
    )
    errors = (*_footnote_errors(article), *_sources_errors(article))
    return ArticleCheck(not errors and all(check.ok for check in checks), checks, errors)


def locate_quote(body: str, quote: str) -> QuoteLocation | None:
    """Where ``quote`` is found in ``body``, by the normalization rule 7 uses, for repair
    feedback.

    A quote that is one continuous passage gives every line it crosses and ``contiguous`` true.
    A quote written over several lines that skips lines of the body gives the body line of each
    non-empty line of the quote, in order, and ``contiguous`` false. ``None`` when the quote is
    not found this way.
    """
    target = normalize(quote)
    if not target:
        return None
    pieces = [normalize(line) for line in split_lines(body)]
    whole = "".join(pieces)
    at = whole.find(target)
    if at >= 0:
        first = _line_at(pieces, at)
        last = _line_at(pieces, at + len(target) - 1)
        return QuoteLocation(tuple(range(first, last + 1)), True)
    segments = [normalize(part) for part in quote.split("\n") if normalize(part)]
    if len(segments) < 2:
        return None
    found, after = [], 0
    for segment in segments:
        for number in range(after, len(pieces)):
            if segment in pieces[number]:
                found.append(number + 1)
                after = number + 1
                break
        else:
            return None
    return QuoteLocation(tuple(found), False)


def _line_at(pieces: list[str], offset: int) -> int:
    """The body line, from 1, that holds the normalized character at ``offset`` of ``pieces``
    joined together."""
    seen = 0
    for number, piece in enumerate(pieces, 1):
        seen += len(piece)
        if offset < seen:
            return number
    return len(pieces)


def _failure(citation: Citation, source: RawSource | None, shown) -> tuple[str, str] | None:
    """The code and the detail of the first rule the citation fails, or None when it fails none.
    ``source`` is None when the raw file is not there."""
    start, end, quote = citation.start_line, citation.end_line, citation.quote
    if not (_is_integer(start) and _is_integer(end) and 1 <= start <= end):
        return "invalid_line_range", f"lines {start}-{end} are not a range of positive integers"
    if source is None:
        return "source_not_found", "the raw file does not exist in this library"
    lines = split_lines(source.body)
    if end > len(lines):
        return "line_range_out_of_bounds", f"lines {start}-{end} are not within the {len(lines)} lines"
    if end - start + 1 > MAX_CITATION_LINES:
        return "range_too_large", f"lines {start}-{end} are more than {MAX_CITATION_LINES} lines"
    if (
        source.body_sha256 is not None
        and hashlib.sha256(source.body.encode("utf-8")).hexdigest() != source.body_sha256
    ):
        return "content_hash_mismatch", "the body of the raw file is not the body that was stored"
    text = normalize(quote)
    if len(text) < MIN_QUOTE_CHARS:
        return "quote_too_short", f"the quote has fewer than {MIN_QUOTE_CHARS} characters"
    cited = "".join(normalize(line) for line in lines[start - 1 : end])
    if text not in cited:
        return "quote_not_found", "the quote is not in the cited lines"
    if shown is not None and not any(first <= start and end <= last for first, last in shown):
        return "lines_not_shown", "the cited lines were not all shown to the model in this run"
    return None


def _footnote_errors(article: Article) -> list[ArticleError]:
    """The citations whose footnote is not in the body and the other way round; then the lack of
    citations."""
    referenced = Counter(key for _, key in article.markers)
    defined = Counter(citation.key for citation in article.citations)
    errors = [
        ArticleError("citation_key_mismatch", key, _unpaired(key, defined, referenced))
        for key in dict.fromkeys(citation.key for citation in article.citations)  # each key once
        if defined[key] != 1 or not referenced[key]
    ]
    errors += [
        ArticleError("citation_key_mismatch", key, f"footnote {key} is in the body and is not defined")
        for key in referenced  # each key once, where it first occurs
        if not defined[key]
    ]
    if not article.citations:
        errors.append(ArticleError("no_citations", None, "the article has no citation"))
    return errors


def _sources_errors(article: Article) -> list[ArticleError]:
    """The sources field of the front matter against the cited files, then against ## Sources."""
    declared = article.frontmatter.get("sources", [])
    if not isinstance(declared, list):
        return [
            ArticleError("sources_mismatch", None, "sources in the front matter is not a list"),
            ArticleError("sources_section_mismatch", None, "sources in the front matter is not a list"),
        ]
    named = set(declared)
    cited = {citation.path for citation in article.citations}
    linked = set(article.sources_section)
    return [
        ArticleError(code, None, detail)
        for code, detail in (
            ("sources_mismatch", _apart(cited, "the cited files", named, "sources")),
            ("sources_section_mismatch", _apart(linked, "## Sources", named, "sources")),
        )
        if detail
    ]


def _apart(left: set[str], left_name: str, right: set[str], right_name: str) -> str:
    """What the two sets do not share, or an empty string when they are the same."""
    asides = [
        f"only in {name}: {', '.join(sorted(paths))}"
        for paths, name in ((left - right, left_name), (right - left, right_name))
        if paths
    ]
    return "; ".join(asides)


def _unpaired(key: str, defined: Counter, referenced: Counter) -> str:
    if defined[key] != 1:
        return f"footnote {key} is defined {defined[key]} times"
    return f"footnote {key} is defined and is not in the body"


def _fence(fence: tuple[str, int] | None, line: str) -> tuple[str, int] | None:
    """The fence that is open after ``line``: one that starts here closes nothing, one that ends
    here must use the same character and be at least as long."""
    marks = FENCE.fullmatch(line)
    if fence is None:
        return (marks[1][0], len(marks[1])) if marks else None
    if marks and marks[1][0] == fence[0] and len(marks[1]) >= fence[1] and not marks[2].strip():
        return None
    return fence


def _outside_code(line: str) -> str:
    """``line`` without its inline code: what lies between a run of backticks and the next run of
    just as many. A run that nothing closes is text, as it is in Markdown."""
    kept: list[str] = []
    opened: list[str] = []  # what lies since the run that is open
    run = 0
    for token in re.split(r"(`+)", line):
        if token.startswith("`"):
            if run == 0:
                run = len(token)
                opened = [token]
            elif len(token) == run:
                run = 0
                opened = []
            else:
                opened.append(token)
        elif run:
            opened.append(token)
        else:
            kept.append(token)
    return "".join(kept + opened)


def _definition(line: str, key: str, article_dir: str) -> Citation:
    """The citation the line defines. ``key`` is its key, already known to be a valid one."""
    match = DEFINITION.fullmatch(line)
    if match is None:
        raise CitationError("the footnote definition does not have the fixed form", key)
    path, _, fragment = (match["enclosed"] if match["enclosed"] is not None else match["bare"]).rpartition(
        "#"
    )
    lines = LINES.fullmatch(fragment)
    if not path or lines is None:
        raise CitationError("the link of a footnote definition does not name a line", key)
    return Citation(
        key,
        _path_of(path, article_dir, key),
        int(lines[1]),
        int(lines[2] or lines[1]),
        match["quote"],
    )


def _path_of(path: str, article_dir: str, key: str | None) -> str:
    """``resolve_path`` for one citation, so that a path that is refused names the citation."""
    try:
        return resolve_path(path, article_dir)
    except CitationError as error:
        raise CitationError(error.detail, key) from None


def _key(key: str) -> str:
    """``key`` when it is ``k`` and digits. A key that is not is no key of a citation, so the error
    names none."""
    if KEY.fullmatch(key) is None:
        raise CitationError(f"the key of a footnote is k followed by digits, not {key!r}")
    return key


def _target(match: re.Match) -> str:
    """What a link names, without the ``#…`` after the path."""
    target = match[1] if match[1] is not None else match[2]
    return target[: target.rindex("#")] if "#" in target else target


def _is_integer(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
