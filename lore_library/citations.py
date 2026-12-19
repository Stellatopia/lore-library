"""Citations of a Wiki article: each one names the lines of a raw source that it quotes.

An article cites with a footnote. The body names it, ``[^k1]``, and one line after the body defines
it::

    [^k1]: "全职员工每个工作日工作八小时。" — [考勤制度](../../raw/articles/2026-12-20-attendance.md#L3)

The link is relative to the article file. Its line numbers are those of the body of the raw file:
the front matter of the raw file is not counted, and ``#L3`` is one line, ``#L120-L126`` a range.

A citation is checked in a fixed order and the first rule it fails is the code of its result:

    1. written as above                                  invalid_citation
    2. the raw file exists                               source_not_found
    3. the lines lie inside the body                     line_range_out_of_bounds
    4. at most MAX_CITATION_LINES lines                  range_too_large
    5. the body is the one that was ingested             content_hash_mismatch
    6. the quote has at least MIN_QUOTE_CHARS characters quote_too_short
    7. the quote is in these lines                       quote_not_found
    8. only when compiling: the model was shown the lines invalid_citation

A quote and the lines are compared after ``normalize``. The program renders the definition from the
citation the model delivered, then reads its own file back and checks it.

This module opens no file and keeps no state. It receives lines, a digest and a status as a
``RawSource``; ``verify_article`` asks ``load`` for the raw file a citation names.
"""

import hashlib
import posixpath
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from itertools import cycle

from lore_library import frontmatter

MAX_CITATION_LINES = 50
MIN_QUOTE_CHARS = 6


class CitationError(ValueError):
    """The article is not written as this library writes a citation."""


@dataclass(frozen=True)
class RawSource:
    path: str  # raw/articles/2026-12-20-attendance.md, below the library
    lines: tuple[str, ...]  # the lines of the body; lines[0] is line 1
    body_sha256: str  # of the body as it was ingested; see body_sha256
    status: str  # current, superseded or expired
    title: str = ""
    line_offset: int = 0  # the line in the editor is the line of the body plus this
    page_of_line: Callable[[int], int | None] | None = None


@dataclass(frozen=True)
class Citation:
    key: str  # k1
    path: str  # the raw file, below the library
    start_line: int
    end_line: int
    quote: str


@dataclass(frozen=True)
class Check:
    """The result for one citation. ``code`` is None when it passed. ``file_line_start`` and
    ``page`` are None unless the cited lines lie inside the raw file, and so is ``status``."""

    citation: Citation
    ok: bool
    code: str | None
    file_line_start: int | None
    page: int | None
    status: str | None = None


@dataclass(frozen=True)
class SourceLink:
    """One line of ``## Sources``: a raw file, its title and what the article took from it."""

    path: str  # the raw file, below the library
    title: str
    note: str


@dataclass(frozen=True)
class Article:
    frontmatter: dict
    body: str  # from the title to the first citation definition; [^k<n>] left in place
    references: tuple[str, ...]  # the keys the body names, in order; not those of the two sections
    citations: tuple[Citation, ...]  # as defined, in the order of the file
    see_also: tuple[str, ...]  # the lines of ## See Also as written
    sources: tuple[SourceLink, ...]  # the lines of ## Sources


# ---- comparing quotes ---------------------------------------------------------------

_DROPPED = "*_`~<>"
_CURVED = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


def normalize(text):
    """``text`` as a quote is compared with the source: fullwidth characters made halfwidth, all
    whitespace and the emphasis marks of Markdown removed, curly quotes made straight.

    A line break, a space more or less, a pair of asterisks less: none keeps a quote from matching.
    Every other character must be the same, digits included: 八小时 is not 8 小时.
    """
    text = unicodedata.normalize("NFKC", text)
    return "".join(char for char in text if not char.isspace() and char not in _DROPPED).translate(_CURVED)


def body_sha256(lines):
    """The digest of a body given as its lines, every line ended by LF: the same lines always give
    the same digest, whether or not the file ends with a line break."""
    return hashlib.sha256("".join(f"{line}\n" for line in lines).encode("utf-8")).hexdigest()


# ---- one citation -------------------------------------------------------------------

KEY = re.compile(r"k[0-9]+")
REFERENCE = re.compile(r"\[\^([^\]\s]+)\]")
DEFINITION_START = re.compile(r"\[\^[^\]]+\]: ")  # the start of a definition, well written or not
DEFINITION = re.compile(r'\[\^(?P<key>[^\]]+)\]: "(?P<quote>.*)" — \[(?P<title>[^\]]*)\]\((?P<link>[^()]*)\)')
LINES = re.compile(r"L([0-9]{1,9})(?:-L([0-9]{1,9}))?")


def _below_raw(path):
    return path.startswith("raw/") and all(part not in ("", ".", "..") for part in path.split("/"))


def _link_path(target):
    """The path below the library that the target of a link names, or None.

    An article reaches a raw file through ``..``, as in ``../../raw/articles/x.md``. What follows
    these steps must be below ``raw/`` and must not step up again.
    """
    steps = 0
    while target.startswith("../"):
        target, steps = target[3:], steps + 1
    return target if steps and _below_raw(target) else None


def _is_line(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _form_problem(citation):
    """Why ``citation`` is not written as this library writes one (rule 1), or None."""
    if not isinstance(citation.key, str) or KEY.fullmatch(citation.key) is None:
        return "the key is not k and a number"
    if not isinstance(citation.path, str) or not _below_raw(citation.path):
        return "the path is not a raw file below raw/ without a step up"
    if not (_is_line(citation.start_line) and _is_line(citation.end_line)):
        return "the lines are not positive integers"
    if citation.start_line > citation.end_line:
        return "the first line is after the last line"
    return None


def render_definition(citation, title, article_dir):
    """The one line that defines ``citation`` in an article below ``article_dir`` (``wiki/references``).

    The lines of a quote that runs over several lines are written joined, without the line breaks,
    and each straight double quote becomes a curly one: the definition stays one line and the quote
    still checks against the source.
    """
    problem = _form_problem(citation)
    if problem is not None:
        raise CitationError(f"not a citation this library can write: {problem}")
    last = f"-L{citation.end_line}" if citation.end_line > citation.start_line else ""
    curly = cycle("“”")
    quote = re.sub('"', lambda _match: next(curly), citation.quote.replace("\n", ""))
    link = posixpath.relpath(citation.path, article_dir)
    return f'[^{citation.key}]: "{quote}" — [{title}]({link}#L{citation.start_line}{last})'


def _shown(first, last, allowed):
    """Whether the lines ``first`` to ``last`` all lie inside the ranges the model was shown."""
    line = first
    for low, high in sorted(allowed):
        if low <= line <= high:
            line = high + 1
            if line > last:
                return True
    return False


def _failure(citation, source, allowed):
    """The code of the first rule ``citation`` fails against ``source``, or None."""
    if _form_problem(citation) is not None:
        return "invalid_citation"
    if source is None:
        return "source_not_found"
    first, last = citation.start_line, citation.end_line
    if last > len(source.lines):
        return "line_range_out_of_bounds"
    if last - first + 1 > MAX_CITATION_LINES:
        return "range_too_large"
    if body_sha256(source.lines) != source.body_sha256:
        return "content_hash_mismatch"
    if len(normalize(citation.quote)) < MIN_QUOTE_CHARS:
        return "quote_too_short"
    if normalize(citation.quote) not in normalize("\n".join(source.lines[first - 1 : last])):
        return "quote_not_found"
    if allowed and not _shown(first, last, allowed):
        return "invalid_citation"
    return None


def check_citation(citation, source, *, allowed=()):
    """``citation`` against ``source``, the raw file it names: rules 1 to 7, and rule 8 when
    ``allowed`` holds the ``(first, last)`` line ranges the model was shown.

    ``source`` is None when the raw file does not exist. An ``allowed`` that is empty means that
    rule 8 is not checked. A source that is superseded or expired checks like a current one; its
    status is in the result.
    """
    code = _failure(citation, source, allowed)
    inside = _form_problem(citation) is None and source is not None and citation.end_line <= len(source.lines)
    if not inside:
        return Check(citation, code is None, code, None, None)
    page = source.page_of_line(citation.start_line) if source.page_of_line is not None else None
    return Check(citation, code is None, code, citation.start_line + source.line_offset, page, source.status)


# ---- the whole article --------------------------------------------------------------

BODY, CITATIONS, SEE_ALSO, SOURCES = "body", "citations", "see also", "sources"
SOURCE_ITEM = re.compile(r"- \[(?P<title>[^\]]*)\]\((?P<link>[^()]*)\)(?: — (?P<note>.*))?")
NOT_A_DEFINITION = 'a citation definition is one line: [^k<n>]: "<quote>" — [<title>](<path>#L<line>)'
NOT_A_SOURCE = "a line of ## Sources is `- [<title>](<path to a raw file below raw/>) — <note>`"


def _definition(line):
    """The citation that a line below the body defines; the link must name lines of a raw file."""
    match = DEFINITION.fullmatch(line)
    if match is None:
        raise CitationError(f"{line[:60]!r}: {NOT_A_DEFINITION}")
    link, _, fragment = match["link"].partition("#")
    path, lines = _link_path(link), LINES.fullmatch(fragment)
    if path is None or lines is None:
        raise CitationError(
            f"[^{match['key']}] does not name lines of a raw file below raw/: {match['link']}"
        )
    end = int(lines[2] or lines[1])
    citation = Citation(match["key"], path, int(lines[1]), end, match["quote"])
    problem = _form_problem(citation)
    if problem is not None:
        raise CitationError(f"[^{match['key']}] names {match['link']}: {problem}")
    return citation


def _source_link(line):
    """The raw file that one line of ``## Sources`` links to."""
    match = SOURCE_ITEM.fullmatch(line)
    path = _link_path(match["link"].partition("#")[0]) if match is not None else None
    if path is None:
        raise CitationError(f"{line[:60]!r}: {NOT_A_SOURCE}")
    return SourceLink(path, match["title"], match["note"] or "")


def _named(line):
    """The keys of the citations that ``line`` names; any other footnote is not of this library."""
    keys = [match[1] for match in REFERENCE.finditer(line)]
    for key in keys:
        if KEY.fullmatch(key) is None:
            raise CitationError(f"[^{key}] is not a citation of this library: the key is k and a number")
    return keys


def _unbalanced(article):
    """How the citations the article names and the ones it defines differ, or None.

    One-to-one: every key is named once and defined once.
    """
    named, defined = Counter(article.references), Counter(citation.key for citation in article.citations)
    for key, count in named.items():
        if count != 1:
            return f"[^{key}] is named {count} times in the article"
        if key not in defined:
            return f"[^{key}] is named in the article and not defined"
    for key, count in defined.items():
        if count != 1:
            return f"[^{key}] is defined {count} times"
        if key not in named:
            return f"[^{key}] is defined and not named in the article"
    return None


def _article_problem(article):
    """Why the article is not whole, or None: its citations match its definitions, it cites at least
    once, and the ``sources`` of its front matter and the links of ``## Sources`` are the raw files
    it cites."""
    problem = _unbalanced(article)
    if problem is not None:
        return problem
    if not article.citations:
        return "the article cites no line of any raw file"
    listed = article.frontmatter.get("sources")
    if not isinstance(listed, list) or not all(isinstance(path, str) for path in listed):
        return "the front matter does not list its sources as a list of paths"
    cited, listed = {citation.path for citation in article.citations}, set(listed)
    if cited != listed:
        return f"the sources of the front matter {sorted(listed)} are not the raw files cited {sorted(cited)}"
    linked = {link.path for link in article.sources}
    if linked != listed:
        return f"the links of ## Sources {sorted(linked)} are not the sources {sorted(listed)}"
    return None


def parse_article(text):
    """The article in ``text``: its front matter, body, citations, See Also and Sources.

    The body runs from the title to the first citation definition, with the names of the citations
    (``[^k1]``) in place. After the citations only ``## See Also`` and ``## Sources`` follow. Only the
    body names a citation: a ``[^k1]`` in the two sections counts for nothing, and a definition the
    body does not name is refused.

    ``CitationError`` when the text is not written this way: a front matter that cannot be read, a
    definition that is not one line in the form above, a footnote whose key is not ``k`` and a
    number, a link that names no lines of a raw file below ``raw/``, and a citation the article
    names but does not define or the reverse.
    """
    try:
        data, rest = frontmatter.parse(text)
    except frontmatter.FrontmatterError as error:
        raise CitationError(str(error)) from None
    body, references, citations, see_also, links = [], [], [], [], []
    zone = BODY
    for line in rest.split("\n"):
        if DEFINITION_START.match(line):  # a definition of a citation, or a line that should be one
            if zone not in (BODY, CITATIONS):
                raise CitationError("the citations are defined before ## See Also")
            citations.append(_definition(line))
            zone = CITATIONS
            continue
        keys = _named(line)
        if zone is BODY:  # a key the two sections name is not a citation of the body
            references.extend(keys)
        if line.startswith("#"):
            if line == "## See Also":
                zone = SEE_ALSO
            elif line == "## Sources":
                zone = SOURCES
            elif zone == BODY:
                body.append(line)
            else:
                raise CitationError(f"only ## See Also and ## Sources follow the citations: {line[:60]!r}")
        elif zone == BODY:
            body.append(line)
        elif not line.strip():
            continue
        elif zone == CITATIONS:
            raise CitationError(
                f"only citations are defined after the body, then the two sections: {line[:60]!r}"
            )
        elif zone == SEE_ALSO:
            see_also.append(line)
        else:
            links.append(_source_link(line))
    while body and not body[-1].strip():
        body.pop()
    article = Article(
        data, "\n".join(body), tuple(references), tuple(citations), tuple(see_also), tuple(links)
    )
    problem = _unbalanced(article)
    if problem is not None:
        raise CitationError(problem)
    return article


_NOTHING_SHOWN = ((0, 0),)  # line 0 is in no raw file: no line of that file was shown to the model


def verify_article(article, load, *, shown=None):
    """Every citation of ``article`` checked against its raw file, in the order of the article.

    ``load`` returns the ``RawSource`` of a path below the library, or None when the file does not
    exist. ``shown`` is the line ranges of each raw file the model was shown this time, by path;
    when it is given, a citation to lines outside them fails rule 8. ``shown`` None: not compiling.

    ``CitationError`` when the article is not whole: a citation it names and does not define or the
    reverse, no citation, a ``sources`` in its front matter or links in ``## Sources`` that are not
    the raw files it cites. A citation that fails is a ``Check`` in the result.
    """
    problem = _article_problem(article)
    if problem is not None:
        raise CitationError(problem)
    loaded, checks = {}, []
    for citation in article.citations:
        if citation.path not in loaded:
            loaded[citation.path] = load(citation.path)
        allowed = () if shown is None else shown.get(citation.path, _NOTHING_SHOWN)
        checks.append(check_citation(citation, loaded[citation.path], allowed=allowed))
    return checks
