"""Retrieval over the ``files`` storage (LL-L6a-2 #144): search the Wiki of a library, follow the
citations of a hit to the lines of the original, and fall back to the raw layer when the Wiki
cannot give a verified reference.

No model and no credentials are needed. The three steps of a query, the verification of a hit's
citations and the search of ``raw/`` are here; ``POST /v1/libraries/{library_id}/search`` is the
route. ``search_library()`` is what [L7a] #146 asks: it answers the hits, the ``retrieval`` part
of the processing record and whether the raw layer was searched. Reads look at the work tree as
it is; nothing calls ``sync()``.
"""

import hashlib
import json
import math
import posixpath
import re
import unicodedata
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from lore_library import frontmatter
from lore_library.citations import CitationError, check_citation, parse_article, split_lines
from lore_library.files_api import opened_library, search_admission
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import DiskLibrary, valid_name
from lore_library.library_git import LibraryError
from lore_library.library_hub import HUB
from lore_library.problems import Problem
from lore_library.runs import new_run
from lore_library.source_view import SourceFileError, read_lines

ITEM = "/v1/libraries/{library_id}"
SEARCH = ITEM + "/search"
MULTI_SEARCH = "/v1/search"
LIBRARY_IDS_MOST = 50
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? @@")
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
SINGLE_STOPWORDS = frozenset("有是的")
STOPWORDS = frozenset(
    [
        "有",
        "是",
        "的",
        "什么",
        "怎么",
        "如何",
        "多少",
        "哪些",
        "哪个",
        "可以",
        "是否",
        "为什么",
        "现在",
        "目前",
        "当前",
        "最新",
        "告诉",
        "解释",
        "一下",
    ]
)
AFTER_LINES = 10
RAW_HEADER_LINES = 20
RAW_CONTEXT_LINES = 2
MAX_SOURCE_REFS = 10
DEFAULT_TOP_K = 5
QUERY_LONGEST = 500
TOP_K_MOST = 20


# -- the queries -------------------------------------------------------------------------------


def _normalized(text: str) -> str:
    """Unicode compatibility normalization, every punctuation mark turned into a space."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(" " if unicodedata.category(char).startswith("P") else char for char in text)


def _runs(text: str):
    """The runs of Han characters and of alphanumeric characters of one normalized query, each
    with the place it starts at."""
    runs, kind, start, chars = [], None, 0, []
    for index, char in enumerate(text):
        if HAN.match(char):
            this = "han"
        elif char.isalnum():
            this = "alnum"
        else:
            this = None
        if this != kind:
            if kind is not None and chars:
                runs.append((kind, "".join(chars), start))
            kind, start, chars = this, index, []
        if this is not None:
            chars.append(char)
    if kind is not None and chars:
        runs.append((kind, "".join(chars), start))
    return runs


def _han_pieces(run: str, start: int):
    """The pieces of one run of Han characters between the single-character stopwords."""
    pieces, first = [], 0
    for index, char in enumerate(run):
        if char in SINGLE_STOPWORDS:
            if first < index:
                pieces.append((run[first:index], start + first))
            first = index + 1
    if first < len(run):
        pieces.append((run[first:], start + first))
    return pieces


def _joined_words(piece: str, start: int, corpus: str) -> list[tuple[str, int]]:
    """The words of one piece of Han text: its bigrams that the corpus holds, joined while the
    joined word lies in the corpus, at most eight characters long."""
    bigrams = [
        (piece[index : index + 2], start + index)
        for index in range(len(piece) - 1)
        if piece[index : index + 2] in corpus and piece[index : index + 2] not in STOPWORDS
    ]
    used = [False] * len(bigrams)
    words = []
    for index, (bigram, where) in enumerate(bigrams):
        if used[index]:
            continue
        used[index] = True
        word = bigram
        following = index + 1
        while following < len(bigrams) and len(word) < 8:
            if used[following]:
                following += 1
                continue
            next_bigram = bigrams[following][0]
            if next_bigram[0] != word[-1] or word + next_bigram[1] not in corpus:
                break
            word += next_bigram[1]
            used[following] = True
            following += 1
        if word not in STOPWORDS:
            words.append((word, where))
    return words


def split_query(query: str, corpus: str) -> list[str]:
    """The words of ``query`` to search for, at most three, longest first. ``corpus`` is the full
    text of the layer that is searched, work tree included: a word the corpus does not hold is
    not worth a search."""
    lowered = corpus.lower()
    words = []
    for kind, run, start in _runs(_normalized(query)):
        if kind == "alnum":
            word = run.lower()
            if len(word) >= 2 and word in lowered:
                words.append((word, start))
            continue
        for piece, where in _han_pieces(run, start):
            words += _joined_words(piece, where, corpus)
    kept, seen = [], set()
    for word, where in words:
        if word not in seen:
            seen.add(word)
            kept.append((word, where))
    kept.sort(key=lambda item: (-len(item[0]), item[1]))
    return [word for word, _ in kept[:3]]


def _corpus(library: DiskLibrary, layer: str, read_admitted=None) -> str:
    """Only admitted files may contribute words to a scoped raw search.
    A file that cannot be read is skipped (LL-188-5)."""
    root = library.path / layer
    texts = []
    if root.is_dir():
        for path in sorted(root.rglob("*.md")):
            relative = path.relative_to(root)
            if any(part.startswith(".") for part in relative.parts[:-1]):
                continue
            filename = f"{layer}/{relative}"
            if read_admitted is not None:
                snapshot = read_admitted(filename)
                if snapshot is not None:
                    texts.append(snapshot[0].decode("utf-8"))
                continue
            try:
                texts.append(library.read_bytes(filename).decode("utf-8"))
            except (LibraryError, OSError, UnicodeDecodeError):
                continue
    return "\n".join(texts)


# -- what QMD answers --------------------------------------------------------------------------


def _line_count(path: Path) -> int | None:
    try:
        return len(split_lines(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        return None


def _qmd_results(raw, name):
    """Validate the CLI response before using its file paths or recording hits."""
    invalid = Problem("runtime-unavailable", detail="invalid qmd search output")
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(rows, list):
        raise invalid
    prefix = f"qmd://{name}/"
    for row in rows:
        if not isinstance(row, dict):
            raise invalid
        uri, line, score = row.get("file"), row.get("line"), row.get("score", 0)
        if (
            not isinstance(uri, str)
            or not uri.startswith(prefix)
            or "\0" in uri
            or any(part in {"", ".", ".."} for part in uri[len(prefix) :].split("/"))
            or type(line) is not int
            or line < 1
            or type(score) not in (int, float)
            or (isinstance(score, float) and not math.isfinite(score))
            or not isinstance(row.get("snippet", ""), str)
        ):
            raise invalid
    return rows


def qmd_search(call, query, collections, top_k, root=None) -> list[dict]:
    """One QMD search of one collection, its results parsed: ``filename``, ``match_line``,
    ``start_line``, ``end_line``, ``score``, ``snippet`` and ``qmd_title``."""
    # TODO(主路径外): 多个 collection 一次搜的合并没有做；现在只用一个 collection。
    name = collections[0]
    from lore_library.files_index import ran

    raw = ran(call, "search", "-c", name, "-n", str(top_k), "--format", "json", "--", query)
    results = _qmd_results(raw, name)
    layer = "raw" if name.startswith("raw-") else "wiki"
    hits = []
    for result in results:
        filename = result["file"].removeprefix(f"qmd://{name}/")
        snippet = result.get("snippet") or ""
        hunk = HUNK.search(snippet)
        match_line = int(result["line"])
        if hunk:
            start = int(hunk.group(1))
            count = max(int(hunk.group(2)) if hunk.group(2) is not None else 1, 1)
            end = start + count - 1
        else:
            start = end = match_line
        if root is not None:
            total = _line_count(Path(root) / layer / filename)
            if total is not None:
                end = min(end, total)
        body = snippet.split("\n", 1)[1] if "\n" in snippet else ""
        hits.append(
            {
                "filename": filename,
                "match_line": match_line,
                "start_line": start,
                "end_line": end,
                "score": result.get("score", 0),
                "snippet": body,
                "qmd_title": result.get("title") or "",
            }
        )
    return hits


def _is_index(filename: str) -> bool:
    return filename.rsplit("/", 1)[-1] == "_index.md"


def _merge(columns, top_k):
    """The columns of the words, taken by rank in turn: one hit per file, at most ``top_k``."""
    merged, seen = [], set()
    depth = 0
    while len(merged) < top_k:
        added = False
        for column in columns:
            if depth >= len(column):
                continue
            hit = column[depth]
            if hit["filename"] in seen:
                continue
            seen.add(hit["filename"])
            merged.append(hit)
            added = True
            if len(merged) == top_k:
                break
        if not added and all(depth >= len(column) for column in columns):
            break
        depth += 1
    return merged


def _layer_hits(call, query, collection, top_k, library, layer, read_admitted=None, map_hit=None):
    """The hits of one layer by the three steps, and the words actually searched."""
    # Raw ranges come from the admitted source, so QMD need not read files to clamp its ranges.
    root = library.path if layer == "wiki" else None

    def column(term):
        hits = []
        for hit in qmd_search(call, term, [collection], top_k, root):
            if _is_index(hit["filename"]):
                continue
            ranked = {**hit, "original_rank": len(hits) + 1}
            hits.append(ranked)
        if map_hit is None:
            return hits
        return [mapped for hit in hits if (mapped := map_hit(hit)) is not None]

    found = column(query)
    if found:
        return found, [query]
    words = split_query(query, _corpus(library, layer, read_admitted))
    if not words:
        return [], [query]
    columns, queries = [], [query]
    for word in words:
        if word not in queries:
            queries.append(word)
        columns.append(column(word))
    return _merge(columns, top_k), queries


# -- the original of a Wiki hit ----------------------------------------------------------------


@dataclass
class SearchOutcome:
    hits: list
    retrieval: dict
    fallback: bool
    queries: list[str]
    qmd_unavailable: bool = False
    index_missing: bool = False


def _unavailable_outcome(query, library, detail=None) -> SearchOutcome:
    """What a search answers when QMD cannot be used: no hits, the fallback marker, and a warning
    in the processing record saying why."""
    wiki_id = str(library.config().get("wiki_id"))
    warning = "QMD unavailable"
    if detail:
        warning += f": {detail}"
    retrieval = {
        "libraries": [
            {
                "library_id": wiki_id,
                "wiki": {"queries": [query], "hits": 0, "verified_refs": 0},
            }
        ],
        "rejected": [],
        "article_errors": [],
        "warnings": [warning],
    }
    return SearchOutcome([], retrieval, True, [query], qmd_unavailable=True, index_missing=False)


def _records_of(library):
    if not (library.path / "raw").is_dir():
        return {}
    return {record["path"]: record for record in library.sources()}


def _raw_source(library, path, cache):
    if path not in cache:
        try:
            cache[path] = library.read_source(path)
        except (LibraryError, OSError, ValueError, SourceFileError):
            cache[path] = None
    return cache[path]


def _excerpt(library_id, record, source, citation, check, cited_by, revision):
    lines = read_lines(source, citation.start_line, citation.end_line)
    excerpt = {
        "library_id": library_id,
        "source_id": record["source_id"],
        "version": revision,
        "path": citation.path,
        "title": source.title or Path(citation.path).stem,
        "type": citation.path.split("/")[1] if citation.path.count("/") >= 2 else "",
        "status": source.status,
        "start_line": citation.start_line,
        "end_line": citation.end_line,
        "file_line_start": check.file_line_start,
        "page": check.page,
        "text": "\n".join(line.text for line in lines),
        "content_sha256": hashlib.sha256(source.body.encode("utf-8")).hexdigest(),
        "cited_by": cited_by,
    }
    if lines and lines[0].source_line is not None:
        excerpt["source_line"] = lines[0].source_line
    return excerpt


def _marker_lines(article, key):
    return [line for line, marker in article.markers if marker == key]


def _candidates(article, first, last):
    return [
        citation
        for citation in article.citations
        if any(first <= line <= last for line in _marker_lines(article, citation.key))
    ]


def _article_fields(article, text, filename):
    fields = article.frontmatter if article is not None else {}
    if article is not None:
        body = article.body
    else:
        try:
            body = frontmatter.split(text)[1]
        except FrontmatterError:
            body = text
    title = fields.get("title")
    if not isinstance(title, str) or not title.strip():
        title = next((line[2:].strip() for line in body.split("\n") if line.startswith("# ")), "")
    if not title:
        title = Path(filename).name.removesuffix(".md")
    category = fields.get("category")
    if not isinstance(category, str) or not category.strip():
        category = posixpath.dirname(filename).rsplit("/", 1)[-1] or None
    updated = fields.get("updated")
    return {
        "title": title,
        "category": category,
        "updated": updated if isinstance(updated, str) else None,
        "needs_recompile": fields.get("lore_needs_recompile") == "true",
    }


def _select_citations(article, start_line, end_line, library, cache, rejected):
    """The verified citations of the chosen step, with the status of the mapping. Each failed
    check of a step tried is put in ``rejected`` with the step it came from."""
    steps = (
        ("range", _candidates(article, start_line, end_line)),
        ("after", _candidates(article, end_line + 1, end_line + AFTER_LINES)),
        ("whole", list(article.citations)),
    )
    verified, chosen_step, chosen_count = [], "whole", 0
    for step, candidates in steps:
        if not candidates:
            continue
        passed = []
        for citation in candidates:
            source = _raw_source(library, citation.path, cache)
            check = check_citation(citation, source)
            if check.ok:
                passed.append((citation, check, source))
            else:
                rejected.append(
                    {
                        "path": citation.path,
                        "key": citation.key,
                        "code": check.code,
                        "selection": step,
                    }
                )
        if passed:
            verified, chosen_step, chosen_count = passed, step, len(candidates)
            break
    if not verified:
        return [], "missing", chosen_step
    return verified, ("mapped" if len(verified) == chosen_count else "partial"), chosen_step


def _map_wiki_hit(
    hit, library, wiki_id, library_name, library_title, revision, records, cache, found, gate, strict
):
    filename = f"wiki/{hit['filename']}"
    article_dir = posixpath.dirname(filename)
    try:
        text = library.read_bytes(filename).decode("utf-8")
    except (LibraryError, OSError, UnicodeDecodeError) as error:
        # one unreadable hit stays, mapped as missing; the request does not fail (LL-188-5)
        found["warnings"].append(f"{filename}: 读不了，跳过（{type(error).__name__}: {error}）")
        text = None
    article = None
    fields = _article_fields(None, "", filename)
    if text is not None:
        try:
            article = parse_article(text, article_dir)
        except FrontmatterError as error:
            found["article_errors"].append(
                {"path": filename, "code": "invalid_frontmatter", "detail": str(error)}
            )
            article = None
        except CitationError as error:
            found["article_errors"].append(
                {"path": filename, "code": "invalid_citation", "detail": str(error)}
            )
            article = None
        fields = _article_fields(article, text, filename)
    source_refs, source_count, status, verified = [], 0, "missing", []
    if article is not None:
        verified, status, _ = _select_citations(
            article, hit["start_line"], hit["end_line"], library, cache, found["rejected"]
        )
        source_count = len(verified)
        found["verified_refs"] += source_count
        if strict:
            # In a library the knowledge network answers for, a wiki hit serves only when every
            # citation names an original the check releases and at least one reference verifies.
            # Otherwise the whole hit stays out — title and snippet included — so no part of it
            # stands in for an original the library has not released (#552).
            if not verified or any(not gate(citation.path) for citation in article.citations):
                return None
        seen = {}
        for citation, check, source in verified:
            record = records.get(citation.path)
            if record is None:
                continue
            key = (record["source_id"], citation.start_line, citation.end_line)
            cited_by = {"path": filename, "key": citation.key}
            if key in seen:
                seen[key]["cited_by"].append(cited_by)
                continue
            excerpt = _excerpt(wiki_id, record, source, citation, check, [cited_by], revision)
            seen[key] = excerpt
            source_refs.append(excerpt)
    elif strict:
        # A hit whose page cannot be read or parsed names no verifiable reference at all; under
        # the check it stays out whole — title and snippet included — however the old index
        # replays it (#552). Without the check it keeps the behaviour it had.
        return None
    return {
        "layer": "wiki",
        "original_rank": hit["original_rank"],
        "score": hit["score"],
        "library_id": wiki_id,
        "library_name": library_name,
        "library_title": library_title,
        "title": fields["title"],
        "category": fields["category"],
        "updated": fields["updated"],
        "needs_recompile": fields["needs_recompile"],
        "snippet": hit["snippet"],
        "filename": filename,
        "start_line": hit["start_line"],
        "end_line": hit["end_line"],
        "match_line": hit["match_line"],
        "mapping_status": status,
        "source_count": source_count,
        "source_refs": source_refs,
    }


# -- the original of a raw hit -----------------------------------------------------------------


def _map_raw_hit(
    hit, library, wiki_id, library_name, library_title, revision, records, warnings, read_admitted
):
    filename = f"raw/{hit['filename']}"
    if read_admitted is not None:
        snapshot = read_admitted(filename)
        if snapshot is None:
            return None
    try:
        source = (
            library.source_view(filename, *snapshot)
            if read_admitted is not None
            else library.read_source(filename)
        )
    except (LibraryError, OSError, ValueError, SourceFileError):
        warnings.append(f"{filename}: 文件头读不了，跳过")
        return None
    record = records.get(filename)
    if record is None:
        warnings.append(f"{filename}: 文件头读不了，跳过")
        return None
    total = len(split_lines(source.body))
    match_line = hit["match_line"]
    if match_line > source.line_offset and total:
        body_line = min(match_line - source.line_offset, total)
        start = max(1, body_line - RAW_CONTEXT_LINES)
        end = min(total, body_line + RAW_CONTEXT_LINES)
    else:
        start, end = 1, min(RAW_HEADER_LINES, total)
    if start > end:
        start, end = 1, 0
    lines = read_lines(source, start, end) if start <= end else []
    title = source.title or Path(filename).stem
    text = "\n".join(line.text for line in lines)
    excerpt = {
        "library_id": wiki_id,
        "source_id": record["source_id"],
        "version": revision,
        "path": filename,
        "title": title,
        "type": filename.split("/")[1] if filename.count("/") >= 2 else "",
        "status": source.status,
        "start_line": start,
        "end_line": end,
        "file_line_start": lines[0].file_line if lines else start + source.line_offset,
        "page": lines[0].page if lines else None,
        "text": text,
        "content_sha256": hashlib.sha256(source.body.encode("utf-8")).hexdigest(),
        "cited_by": [],
    }
    if lines and lines[0].source_line is not None:
        excerpt["source_line"] = lines[0].source_line
    # A stale index can still supply another version's text at an admitted path.
    snippet = hit["snippet"]
    if read_admitted is not None and snippet not in source.body:
        snippet = ""
    return {
        "layer": "raw",
        "original_rank": hit["original_rank"],
        "score": hit["score"],
        "library_id": wiki_id,
        "library_name": library_name,
        "library_title": library_title,
        "title": title,
        "category": None,
        "updated": None,
        "needs_recompile": None,
        "snippet": snippet,
        "filename": filename,
        "start_line": excerpt["file_line_start"],
        "end_line": lines[-1].file_line if lines else excerpt["file_line_start"],
        "match_line": match_line,
        "mapping_status": "mapped",
        "source_count": 1,
        "source_refs": [excerpt],
    }


# -- the search of one library -----------------------------------------------------------------


def search_library(library: DiskLibrary, query: str, top_k: int, call, home, admission=None) -> SearchOutcome:
    """Search the Wiki of ``library`` for ``query``; when there is no hit or none of its hits has
    a verified reference, search ``raw/`` as well. Every read sees the work tree as it is. When
    QMD is unavailable or fails, the request falls back instead of raising; when the index had
    not been built for the library, ``index_missing`` says so and it is built on demand.

    ``admission`` is the knowledge network's effectiveness check as ``source_approval`` answers
    it: ``(library_id, source_id, version)`` to whether this live original may serve a search
    (#552). With the check, a wiki hit serves only when every citation names a released original
    and at least one reference verifies; a hit that cannot prove this stays out whole — title and
    snippet included — however the index or a stale ranking names it, and a raw hit of a refused
    original stays out too. None — a library outside any network — admits everything, as searches
    answered before #472 provided the check.
    """
    from lore_library.files_index import built_of, collection_names, qmd_reachable

    wiki_id = str(library.config().get("wiki_id"))
    config = library.config()
    library_name = library.path.name
    library_title = config.get("title") or library_name
    wiki_name, raw_name = collection_names(wiki_id)
    if not qmd_reachable(call):
        return _unavailable_outcome(query, library)
    index_missing = not built_of(home, library)
    try:
        return _search_built(
            library,
            query,
            top_k,
            call,
            home,
            wiki_id,
            wiki_name,
            raw_name,
            library_name,
            library_title,
            index_missing,
            admission,
        )
    except Problem as error:
        if error.kind != "runtime-unavailable":
            raise
        return _unavailable_outcome(query, library, error.detail)


def _admission_gate(admission, library, wiki_id, revision, records):
    """The check of one path, asked once per source: is the original there now an effective one
    the search may return? None — no network on this service — admits every path. Versions come
    from the adding commits of the files, the library revision standing in for a file whose
    adding commit cannot be told, as ``_mapped_source`` reads them. Errors of the admission
    check propagate: without an answer the search fails rather than serving an unapproved
    original."""
    if admission is None:
        return lambda path: True
    source_versions = library.source_versions()
    checked = {}

    def gate(path):
        if path not in checked:
            record = records.get(path)
            checked[path] = record is not None and bool(
                admission(wiki_id, record["source_id"], source_versions.get(path) or revision)["effective"]
            )
        return checked[path]

    return gate


def _raw_reader(admission, library, wiki_id, revision, records):
    """Recheck each read independently. Never reuse a decision from query splitting for a hit."""
    if admission is None:
        return None

    def read_admitted(path):
        record = records.get(path)
        if record is None or record["status"] != "current":
            return None
        with library.locked():
            if library.revision() != revision:
                return None
            version = library.source_versions().get(path) or revision
            if not admission(wiki_id, record["source_id"], version)["effective"]:
                return None
            try:
                current, data, fields = library.record_and_bytes(record["source_id"])
            except (LibraryError, OSError, ValueError):
                return None
            if current != record or library.revision() != revision:
                return None
            return data, fields

    return read_admitted


def _search_built(
    library,
    query,
    top_k,
    call,
    home,
    wiki_id,
    wiki_name,
    raw_name,
    library_name,
    library_title,
    index_missing,
    admission,
) -> SearchOutcome:
    """``search_library`` once QMD answered its probe; any QMD failure still propagates here."""
    from lore_library.files_index import ensure_current

    if not ensure_current(call, home, library, "wiki"):
        wiki_hits, wiki_queries = [], [query]
    else:
        wiki_hits, wiki_queries = _layer_hits(call, query, wiki_name, top_k, library, "wiki")
    records = _records_of(library)
    revision = library.revision()
    gate = _admission_gate(admission, library, wiki_id, revision, records)
    found = {"rejected": [], "article_errors": [], "warnings": [], "verified_refs": 0}
    cache = {}
    # A hit the admission check excluded outright comes back as None and is not served at all;
    # the counts of the record take the hits that remain.
    mapped_wiki = [
        hit
        for hit in (
            _map_wiki_hit(
                hit,
                library,
                wiki_id,
                library_name,
                library_title,
                revision,
                records,
                cache,
                found,
                gate,
                strict=admission is not None,
            )
            for hit in wiki_hits
        )
        if hit is not None
    ]
    fallback = not mapped_wiki or all(not hit["source_refs"] for hit in mapped_wiki)
    raw_mapped, raw_queries = [], []
    if fallback:
        if ensure_current(call, home, library, "raw"):
            read_admitted = _raw_reader(admission, library, wiki_id, revision, records)
            map_hit = partial(
                _map_raw_hit,
                library=library,
                wiki_id=wiki_id,
                library_name=library_name,
                library_title=library_title,
                revision=revision,
                records=records,
                warnings=found["warnings"],
                read_admitted=read_admitted,
            )
            raw_mapped, raw_queries = _layer_hits(
                call, query, raw_name, top_k, library, "raw", read_admitted, map_hit
            )
    queries = list(wiki_queries)
    for word in raw_queries:
        if word not in queries:
            queries.append(word)
    wiki_entry = {
        "queries": wiki_queries,
        "hits": len(mapped_wiki),
        "verified_refs": found["verified_refs"],
    }
    library_entry = {"library_id": wiki_id, "wiki": wiki_entry}
    if fallback and raw_queries:
        library_entry["raw"] = {"queries": raw_queries, "hits": len(raw_mapped)}
    retrieval = {
        "libraries": [library_entry],
        "rejected": found["rejected"],
        "article_errors": found["article_errors"],
        "warnings": found["warnings"],
    }
    return SearchOutcome(
        mapped_wiki + raw_mapped,
        retrieval,
        fallback,
        queries,
        qmd_unavailable=False,
        index_missing=index_missing,
    )


# -- the search of several libraries -----------------------------------------------------------


def merge_by_rank(outcomes) -> list:
    """The hits of the libraries by rank in turn: round one takes the first hit of every library in
    order, round two the second, and so on. Nothing is cut."""
    merged, depth = [], 0
    while True:
        added = False
        for outcome in outcomes:
            if depth < len(outcome.hits):
                merged.append(outcome.hits[depth])
                added = True
        if not added:
            return merged
        depth += 1


def search_libraries(libraries, query, top_k, call, home, admission=None) -> SearchOutcome:
    """Search every library on its own, as ``search_library`` does, and merge the hits by rank.
    ``top_k`` is the most hits of each layer of each library, not of the answer. ``admission``
    is the effectiveness check ``search_library`` takes: every merged hit of every library
    passes it against its own library first."""
    outcomes = [search_library(library, query, top_k, call, home, admission) for library in libraries]
    retrieval = {"libraries": [], "rejected": [], "article_errors": [], "warnings": []}
    for outcome in outcomes:
        one = outcome.retrieval
        retrieval["libraries"].extend(one["libraries"])
        retrieval["rejected"].extend(one["rejected"])
        retrieval["article_errors"].extend(one["article_errors"])
        retrieval["warnings"].extend(one["warnings"])
    queries = []
    for outcome in outcomes:
        for word in outcome.queries:
            if word not in queries:
                queries.append(word)
    return SearchOutcome(
        merge_by_rank(outcomes),
        retrieval,
        any(outcome.fallback for outcome in outcomes),
        queries,
        qmd_unavailable=any(outcome.qmd_unavailable for outcome in outcomes),
        index_missing=any(outcome.index_missing for outcome in outcomes),
    )


# -- the route ---------------------------------------------------------------------------------


def _reject_constant(value):
    raise ValueError("Non-JSON constant")


async def _object_body(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        raise Problem("invalid-input")
    try:
        values = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        raise Problem("malformed-json") from None
    if not isinstance(values, dict):
        raise Problem("invalid-input")
    return values


def _search_values(values: dict) -> dict:
    """The ``query`` and ``top_k`` of a search request, checked."""
    query = values["query"]
    if not isinstance(query, str):
        raise Problem("invalid-input")
    query = query.strip()
    if not 1 <= len(query) <= QUERY_LONGEST or "\0" in query:
        raise Problem("invalid-input")
    top_k = values.get("top_k", DEFAULT_TOP_K)
    if not isinstance(top_k, int) or isinstance(top_k, bool) or not 1 <= top_k <= TOP_K_MOST:
        raise Problem("invalid-input")
    try:
        query.encode("utf-8")
    except UnicodeError:
        raise Problem("invalid-input") from None
    return {"query": query, "top_k": top_k}


async def search_request(request: Request) -> dict:
    values = await _object_body(request)
    if "query" not in values or set(values) - {"query", "top_k"}:
        raise Problem("invalid-input")
    return _search_values(values)


async def multi_search_request(request: Request) -> dict:
    values = await _object_body(request)
    if "query" not in values or set(values) - {"query", "top_k", "library_ids"}:
        raise Problem("invalid-input")
    checked = _search_values(values)
    ids = values.get("library_ids")
    if "library_ids" in values and (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= LIBRARY_IDS_MOST
        or any(not isinstance(item, str) or not item for item in ids)
        or len(set(ids)) != len(ids)
    ):
        raise Problem("invalid-input")
    return {**checked, "library_ids": ids}


def _public_hit(position, hit):
    return {
        "hit_id": f"qmd:{position}",
        "original_rank": hit["original_rank"],
        "score": {"value": hit["score"], "semantics": "bm25"},
        "layer": hit["layer"],
        "library_id": hit["library_id"],
        "library_name": hit["library_name"],
        "library_title": hit["library_title"],
        "title": hit["title"],
        "category": hit["category"],
        "updated": hit["updated"],
        "needs_recompile": hit["needs_recompile"],
        "snippet": hit["snippet"],
        "document": {
            "filename": hit["filename"],
            "start_line": hit["start_line"],
            "end_line": hit["end_line"],
            "match_line": hit["match_line"],
        },
        "mapping_status": hit["mapping_status"],
        "source_count": hit["source_count"],
        "source_refs": hit["source_refs"][:MAX_SOURCE_REFS],
    }


def _answer_search(request, query, outcome, library_id):
    hits = [_public_hit(position, hit) for position, hit in enumerate(outcome.hits, start=1)]
    response = {
        "query": query,
        "queries": outcome.queries,
        "engine": "qmd",
        "mode": "bm25",
        "fallback": outcome.fallback,
        "qmd_unavailable": outcome.qmd_unavailable,
        "index_missing": outcome.index_missing,
        "hits": hits,
    }
    run = new_run(request.app.state.runtime_dir, "search", library_id)
    record = run.finish({**response, "retrieval": outcome.retrieval})
    response["run_id"] = record["run_id"]
    return response


def _entry_of(hub, library_id):
    """The registry entry of the library ``library_id``, archived or not; ``library-not-found``
    when no entry names it."""
    for name, entry in hub.registry()["wikis"].items():
        if name != HUB and valid_name(name) and entry.get("id") == library_id:
            return entry
    raise LibraryError("library-not-found", str(library_id))


def _selected_libraries(request, ids):
    """The open libraries of one multi search, in the order their hits are merged. Without ids, every
    library in use, by name. With ids, every id is known to exist before any is refused as archived:
    the refusals are bad input, not found, archived, and only then the search."""
    hub = request.app.state.hub
    if ids is None:
        records, _warnings = hub.libraries(status="active")
        ids = [record["id"] for record in records]
    else:
        for library_id in ids:
            _entry_of(hub, library_id)
        for library_id in ids:
            hub.entry(library_id)  # 409 library-archived
    return [request.app.state.libraries.get(library_id) for library_id in ids]


search_router = APIRouter()


@search_router.post(SEARCH, operation_id="searchLibrary")
async def search_route(
    request: Request,
    library_id: str,
    values: dict = Depends(search_request),  # noqa: B008 - the body is checked before the library is opened
    library: DiskLibrary = Depends(opened_library),  # noqa: B008
):
    from starlette.concurrency import run_in_threadpool

    outcome = await run_in_threadpool(
        search_library,
        library,
        values["query"],
        values["top_k"],
        request.app.state.qmd,
        request.app.state.qmd_home,
        search_admission(request),
    )
    return _answer_search(request, values["query"], outcome, str(library.config().get("wiki_id")))


@search_router.post(MULTI_SEARCH, operation_id="searchLibraries")
async def search_libraries_route(
    request: Request,
    values: dict = Depends(multi_search_request),  # noqa: B008 - the body is checked before the libraries are opened
):
    from starlette.concurrency import run_in_threadpool

    libraries = _selected_libraries(request, values["library_ids"])
    outcome = await run_in_threadpool(
        search_libraries,
        libraries,
        values["query"],
        values["top_k"],
        request.app.state.qmd,
        request.app.state.qmd_home,
        search_admission(request),
    )
    first_id = str(libraries[0].config().get("wiki_id")) if libraries else ""
    return _answer_search(request, values["query"], outcome, first_id)
