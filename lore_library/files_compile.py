"""Reading the Wiki and the backlog, and the run records, under the ``files`` storage (LL-L4b-1).

Three read-only routes: the list of articles, one article, and the three backlog lists the survey
of a compile computes. None of them writes: no ``sync``, no commit, a hand edit that is not
committed is read as it is on disk.

An article is a file below ``wiki/concepts``, ``topics`` or ``references`` that
``parse_article`` can read (no ``CitationError``, no ``FrontmatterError``) and that carries at
least one citation. A file the front matter of which cannot be read, one that cannot be parsed,
and one without a single footnote are not articles: they stand in no list and take no part in a
compile, and their paths are said in ``warnings``. ``generate``, the compile itself and the
report are LL-L4b-2; the relations are LL-L4d.
"""

import posixpath

from fastapi import APIRouter, Depends, Request

from lore_library.citations import (
    CitationError,
    check_citation,
    parse_article,
    verify_article,
)
from lore_library.files_api import opened_library
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import DiskLibrary, LibraryError
from lore_library.problems import Problem
from lore_library.runs import read_run

# TODO(主路径外): ``scope="all"`` of a compile (every source uncovered, every article flagged) is
# a choice of the compile (LL-L4b-2); this survey knows only the ordinary one.

ITEM = "/v1/libraries/{library_id}"
WIKI = ITEM + "/wiki"
ARTICLE = WIKI + "/{filename}"
BACKLOG = WIKI + "/backlog"
RUN = "/v1/runs/{run_id}"
STALE_STATUSES = ("expired", "superseded")  # citing one of these is what makes an article stale


def load_source(library):
    """The source a citation names, as ``check_citation`` takes it, or None when there is none."""

    def load(path):
        try:
            return library.read_source(path)
        except LibraryError:
            return None

    return load


def readable_articles(library):
    """The articles of the library, each with its text and what ``parse_article`` read of it, by
    path; and the paths of the files that are not articles: the front matter of some cannot be
    read, some cannot be parsed, some carry not a single footnote."""
    warnings = []
    unreadable = []
    held = []
    for record in library.articles(unreadable=unreadable):
        path = record["path"]
        try:
            text = library.read_bytes(path).decode("utf-8")
            article = parse_article(text, posixpath.dirname(path))
        except (LibraryError, UnicodeDecodeError, CitationError, FrontmatterError):
            warnings.append(path)
            continue
        result = verify_article(article, load_source(library))
        if any(error.code == "no_citations" for error in result.errors):
            warnings.append(path)
            continue
        held.append({**record, "text": text, "article": article})
    warnings.extend(unreadable)
    return sorted(held, key=lambda item: item["path"]), warnings


def needs_recompile(fields):
    """Whether the article is flagged for a rewrite: ``lore_needs_recompile`` is the string
    ``true``. The values of a front matter are strings, so a boolean is never equal."""
    return fields.get("lore_needs_recompile") == "true"


def survey(library):
    """The three lists a compile starts from, as the ``backlog`` answers them.

    ``uncovered``: a source that is current and is named in the ``sources`` field of no article.
    ``flagged``: an article whose ``lore_needs_recompile`` is ``true``. ``stale``: an article the
    stale sources of which, computed now from the statuses the raw files carry, are not the ones
    its ``lore_stale_sources`` records — a hand edit of a status, or a library adopted as it is,
    shows here.
    """
    articles, warnings = readable_articles(library)
    statuses = {record["path"]: record["status"] for record in library.sources()}
    covered = {path for item in articles for path in (item["frontmatter"].get("sources") or [])}
    uncovered = [
        {"path": record["path"], "title": record["title"], "type": record["type"]}
        for record in library.sources()
        if record["status"] == "current" and record["path"] not in covered
    ]
    flagged, stale = [], []
    for item in articles:
        fields = item["frontmatter"]
        entry = {
            "slug": item["slug"],
            "title": item["title"],
            "path": item["path"],
        }
        if needs_recompile(fields):
            flagged.append(entry)
        now = {path for path in (fields.get("sources") or []) if statuses.get(path) in STALE_STATUSES}
        if now != set(fields.get("lore_stale_sources") or []):
            stale.append(entry)
    return {"uncovered": uncovered, "flagged": flagged, "stale": stale, "warnings": warnings}


def check_of(citation, library):
    """One citation of an article as the route answers it: the lines it names in the body of the
    raw file, and where they are in the file an editor shows, with the page."""
    check = check_citation(citation, load_source(library)(citation.path))
    return {
        "key": citation.key,
        "path": citation.path,
        "start_line": citation.start_line,
        "end_line": citation.end_line,
        "quote": citation.quote,
        "ok": check.ok,
        "code": check.code,
        "detail": check.detail or None,
        "file_line_start": check.file_line_start,
        "file_line_end": check.file_line_end,
        "page": check.page,
    }


def said_article(item, library):
    """One article as the route answers it: the file as it is, and everything read out of it."""
    article, fields = item["article"], item["frontmatter"]
    return {
        "path": item["path"],
        "slug": item["slug"],
        "category": item["category"],
        "text": item["text"],
        "frontmatter": fields,
        "body_start_line": article.body_start_line,
        "checks": [check_of(citation, library) for citation in article.citations],
        "markers": [{"line": line, "key": key} for line, key in article.markers],
        "lore_relations": fields.get("lore_relations", []),
        "needs_recompile": needs_recompile(fields),
    }


wiki = APIRouter()


@wiki.get(WIKI, operation_id="listWikiArticles")
def list_wiki(library_id: str, library: DiskLibrary = Depends(opened_library)):  # noqa: B008 - as the design writes it
    """The articles of the library, by path. The files that are not articles are named in
    ``warnings``, and are in no list here and in the backlog."""
    articles, warnings = readable_articles(library)
    items = [
        {
            "slug": item["slug"],
            "title": item["title"],
            "category": item["category"],
            "path": item["path"],
            "summary": item["frontmatter"].get("summary", ""),
            "tags": item["frontmatter"].get("tags", []),
            "sources": item["frontmatter"].get("sources", []),
            "updated": item["frontmatter"].get("updated", ""),
            "needs_recompile": needs_recompile(item["frontmatter"]),
        }
        for item in articles
    ]
    return {"items": items, "warnings": warnings}


@wiki.get(BACKLOG, operation_id="getWikiBacklog")
def wiki_backlog(library_id: str, library: DiskLibrary = Depends(opened_library)):  # noqa: B008 - as the design writes it
    """The three lists the survey of a compile computes, from the files as they are now: nothing
    is committed, a hand edit that is not committed is counted."""
    return survey(library)


@wiki.get(ARTICLE, operation_id="getWikiArticle")
def get_article(
    filename: str,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """One article, by its file name ``<slug>.md``, looked for in the three category directories.
    No article of that name is 404 ``wiki-not-found``.

    TODO(主路径外): a file that is there but is not an article is 404 here too; what a route says
    of a file the front matter of which cannot be read is not settled yet.
    """
    slug = filename.removesuffix(".md")
    articles, _ = readable_articles(library)
    item = next((held for held in articles if held["slug"] == slug), None)
    if item is None:
        raise Problem("wiki-not-found")
    return said_article(item, library)


runs = APIRouter()


@runs.get(RUN, operation_id="getRun")
def get_run(run_id: str, request: Request):
    """One run record. There is none by that id, or it was never written, is 404
    ``run-not-found``: a run stopped in the middle writes no record."""
    record = read_run(request.app.state.runtime_dir, run_id)
    if record is None:
        raise Problem("run-not-found")
    return record
