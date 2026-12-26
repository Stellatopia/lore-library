"""Prepare request-local mentions from verified retrieval fragments and explicit Wiki relations."""

import hashlib
import io
import json
import re
from datetime import date

from lore_library.citations import footnote_keys
from lore_library.clock import today
from lore_library.files_relations import RELATIONS_FILE, relations_of
from lore_library.library_disk import LibraryError
from lore_library.network.paths import _limit
from lore_library.network.query import _provenance, _Rejection, _same_relation
from lore_library.network.rebuild import _relation_verdict, _relations_text, strip_index_header
from lore_library.network.service import NetworkError
from lore_library.source_view import read_lines


def _current_source(source, day, build):
    if source.status != "current":
        return False
    fields = [source.fields]
    if source.kind == "wiki":
        if not source.wiki_file_sha256 or source.wiki_file_sha256 != source.document["wiki_file_sha256"]:
            return False
        if str(source.fields.get("lore_needs_recompile", "")).lower() == "true":
            return False
        declared = source.fields.get("sources", [])
        if not isinstance(declared, list) or any(
            not isinstance(path, str) or (source.library_id, path) not in build["approved_paths"]
            for path in declared
        ):
            return False
        fields.extend(record.get("frontmatter", {}) for _, _, record, _ in source.citations)
    try:
        for meta in fields:
            start, end = meta.get("lore_valid_from"), meta.get("lore_valid_until")
            if start and date.fromisoformat(start) > day or end and date.fromisoformat(end) < day:
                return False
    except (TypeError, ValueError):
        return False
    return True


def _spans(text, name):
    if isinstance(name, str) and name.strip() and "\n" not in name:
        prefix = r"(?<![A-Za-z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
        suffix = r"(?![A-Za-z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
        for match in re.finditer(prefix + re.escape(name) + suffix, text, re.IGNORECASE):
            yield match.span()


def _mention(source, text, start, end, line, column, endpoint=None):
    surface = text[start:end]
    line += text.count("\n", 0, start)
    previous = text.rfind("\n", 0, start)
    column = column + start if previous < 0 else start - previous
    return {
        "library_id": source["library_id"],
        "source_id": source["source_id"],
        "version": source["version"],
        "content_sha256": source["content_sha256"],
        "path": source["path"],
        "line": line,
        "column": column,
        "end_column": column + len(surface),
        "name": surface,
        "endpoint": endpoint,
        "context": text[max(0, start - 64) : end + 64],
        "context_offset": min(start, 64),
    }


def _position(text, offset):
    return text.count("\n", 0, offset) + 1, offset - text.rfind("\n", 0, offset)


def _fragments(source, text):
    """Locate a retrieved literal once. A Wiki fragment can speak only through its own footnotes."""
    at = source.body.find(text)
    if not text or at < 0 or source.body.find(text, at + 1) >= 0:
        return
    line, col = _position(source.body, at)
    if source.kind == "raw":
        yield source.mapping, text, line, col
        return
    first = line + source.article.body_start_line - 1
    last = first + text.count("\n")
    keys = set(footnote_keys(text)) & {key for n, key in source.article.markers if first <= n <= last}
    for citation, mapping, _, raw in source.citations:
        if citation.key not in keys:
            continue
        lines = "\n".join(line.text for line in read_lines(raw, citation.start_line, citation.end_line))
        start = lines.find(citation.quote)
        if start >= 0 and lines.find(citation.quote, start + 1) < 0:
            row, col = _position(lines, start)
            yield mapping, citation.quote, citation.start_line + row - 1, col


def _relation_mentions(service, build, cache, library_id, row, document, raw_hits, day):
    if not any((library_id, e.get("source_id")) in raw_hits for e in row["evidence"]):
        return
    article = service._verified_document(document["file_source"], build, cache)
    if not _current_source(article, day, build):
        return
    n = row.get("n")
    recorded = relations_of(article.fields)
    if type(n) is not int or not 0 <= n < len(recorded) or not _same_relation(recorded[n], row):
        return
    evidence = service._evidence_for_article(article, row)
    if set(recorded[n].get("evidence", [])) != {entry["key"] for entry in evidence}:
        return

    endpoints = []
    for role in ("subject", "object"):
        name, kind = row.get(role), row.get(role + "_type")
        if (
            not isinstance(name, str)
            or not isinstance(kind, str)
            or not kind
            or str(row.get("subject")).casefold() == str(row.get("object")).casefold()
        ):
            continue
        located = {}
        for entry in evidence:
            quote, lines = entry["quote"], entry["text"]
            at = lines.find(quote)
            if at < 0 or lines.find(quote, at + 1) >= 0:
                if next(_spans(quote, name), None):
                    located.clear()
                    break
                continue
            other = row.get("object" if role == "subject" else "subject")
            for start, end in _spans(quote, name):
                if (
                    isinstance(other, str)
                    and len(other) > len(name)
                    and any(left <= start and end <= right for left, right in _spans(quote, other))
                ):
                    continue
                item = _mention(
                    entry,
                    lines,
                    at + start,
                    at + end,
                    entry["start_line"],
                    1,
                    {
                        "article": article.path,
                        "article_version": article.version,
                        "article_sha256": article.wiki_file_sha256,
                        "position": n,
                        "role": role,
                        "type": kind,
                        "citation": entry["key"],
                    },
                )
                located[(item["source_id"], item["line"], item["column"])] = item
                if len(located) > 1:
                    break
            if len(located) > 1:
                break
        if len(located) == 1:
            endpoints.append(next(iter(located.values())))
    if any(
        left <= (end["line"], end["column"]) and (end["line"], end["end_column"]) <= right
        for end in endpoints
        for left, right in raw_hits.get((library_id, end["source_id"]), ())
    ):
        yield from endpoints


def _candidates(service, build, items, question, revisions):
    day = today()
    cache, labels = {}, {}
    for item in items:
        if item["status"] == "accepted" and item["section"] == "entities" and len(item["file_sources"]) == 1:
            yield None
            name = item.get("entity_name")
            if isinstance(name, str) and name.strip():
                labels.setdefault(item["file_sources"][0], {})[name] = None
    raw_hits, libraries = {}, {}
    for item in items:
        if item["status"] != "accepted" or item["section"] != "chunks" or len(item["file_sources"]) != 1:
            continue
        yield None
        path = item["file_sources"][0]
        document = build["documents"].get(path)
        if not document or document["library_id"] not in build["selected"]:
            continue
        try:
            library, _, _ = service._library_info(document["library_id"], cache.setdefault("libraries", {}))
            if library not in revisions:
                revisions[library] = library.revision()
            source = service._verified_document(path, build, cache)
        except (_Rejection, LibraryError):
            continue
        if item["provenance"] != [_provenance(source)] or not _current_source(source, day, build):
            continue
        text = strip_index_header(item["text"], path).rstrip("\n")
        for original, fragment, line, column in _fragments(source, text):
            libraries[source.library_id] = source.library
            end_line, end_col = _position(fragment, len(fragment))
            right = (line + end_line - 1, end_col + (column - 1 if end_line == 1 else 0))
            raw_hits.setdefault((source.library_id, original["source_id"]), []).append(
                ((line, column), right)
            )
            for name in dict.fromkeys((question, *labels.get(path, {}))):
                yield None
                for start, end in _spans(fragment, name):
                    yield _mention(original, fragment, start, end, line, column)
    by_library = {}
    for document in build["documents"].values():
        if document["library_id"] in libraries:
            by_library.setdefault(document["library_id"], []).append(document)
    for library_id, library in libraries.items():
        docs = by_library[library_id]
        summary = next((doc for doc in docs if doc["kind"] == "relations"), None)
        if not summary:
            continue
        articles = {doc["path"]: doc for doc in docs if doc["kind"] == "wiki"}
        raws = {doc["path"]: doc for doc in docs if doc["kind"] == "raw"}
        source_ids = {doc["source_id"]: doc for doc in raws.values()}
        try:
            lines = io.BytesIO(library.read_bytes(RELATIONS_FILE))
        except LibraryError:
            continue
        admitted = []
        for line in lines:
            yield None  # The budget includes unrelated rows scanned in a hit library.
            try:
                row = json.loads(line)
                if isinstance(row, dict) and _relation_verdict(row, articles, raws, source_ids) is None:
                    admitted.append(row)
            except (UnicodeError, ValueError, TypeError):
                continue
        # Match the current successful build's filtered summary before trusting a related row.
        text = _relations_text(library_id, admitted)
        if hashlib.sha256(text.encode()).hexdigest() != summary["content_sha256"]:
            continue
        for row in admitted:
            if row["kind"] != "concept-relation":
                continue
            yield None
            try:
                yield from _relation_mentions(
                    service, build, cache, library_id, row, articles[row["article"]], raw_hits, day
                )
            except (_Rejection, LibraryError):
                continue


def prepare_mentions(
    service, build, items, question, expansion_budget, result_budget, evidence_chars, *, revisions=None
):
    """Columns are one-based Unicode character positions with an exclusive end."""
    _limit(expansion_budget, "expansion_budget")
    _limit(result_budget, "result_budget")
    _limit(evidence_chars, "evidence_chars")
    result = {
        "network_id": build["network_id"],
        "build_id": build["build_id"],
        "candidates": [],
        "model_inputs": [],
        "checked_candidates": 0,
        "truncated": False,
        "truncated_by": None,
    }
    remaining = evidence_chars
    seen = set()
    if revisions is None:
        revisions = {}
    for item in _candidates(service, build, items, question, revisions):
        if result["checked_candidates"] == expansion_budget:
            result["truncated_by"] = "expansion_budget"
            break
        result["checked_candidates"] += 1
        if item is None:
            continue
        key = (
            item["library_id"],
            item["source_id"],
            item["line"],
            item["column"],
            item["end_column"],
            tuple((item["endpoint"] or {}).items()),
        )
        if key in seen:
            continue
        if len(seen) == result_budget:
            result["truncated_by"] = "result_budget"
            break
        ref = f"M{len(seen) + 1}"
        payload = {
            "ref": ref,
            "mention": item["name"],
            "context": item.pop("context"),
            "offset": item.pop("context_offset"),
        }
        cost = len(json.dumps(payload, ensure_ascii=False))
        if cost > remaining:
            result["truncated_by"] = "evidence_chars"
            break
        remaining -= cost
        seen.add(key)
        result["candidates"].append({"ref": ref, **item})
        result["model_inputs"].append(payload)
    if any(library.revision() != revision for library, revision in revisions.items()):
        raise NetworkError("index-changed", "a supporting library changed during candidate preparation")
    result["truncated"] = result["truncated_by"] is not None
    return result
