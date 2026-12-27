"""Read-only mention evidence for one personal library. Positions count Unicode code points."""

import posixpath
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date

from lore_library.citations import CitationError, normalize, parse_article, split_lines, verify_article
from lore_library.clock import today
from lore_library.files_compile import compiled_sources_changed, stale_sources_changed
from lore_library.files_relations import check_relations, relations_of
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import DiskLibrary, LibraryError


@dataclass(frozen=True)
class SourceRef:
    library_id: str
    source_id: str
    version: int
    content_sha256: str
    path: str


@dataclass(frozen=True)
class Mention:
    source: SourceRef
    name: str
    line: int
    column: int
    end_column: int
    context: str
    context_offset: int  # zero-based offset within context
    article: str | None = None
    citation: str | None = None
    role: str | None = None
    entity_type: str | None = None
    relation: int | None = None


@dataclass(frozen=True)
class Unlocated:
    path: str
    reason: str
    article: str | None = None
    citation: str | None = None
    role: str | None = None


def _available(fields, day):
    if fields.get("lore_status", "current") != "current":
        return False
    first, last = fields.get("lore_valid_from"), fields.get("lore_valid_until")
    try:
        return (not first or date.fromisoformat(first) <= day) and (
            not last or day <= date.fromisoformat(last)
        )
    except (TypeError, ValueError):
        return False


def sources_still_current(library, refs):
    """One final work-tree read per selected source after all libraries' slower identity checks."""
    day = today()
    for ref in refs:
        try:
            data = library.read_bytes(ref.path)
            record = library.record_from_bytes(ref.path, data)
            fields = record["frontmatter"]
            if (
                record["source_id"] != ref.source_id
                or record["content_sha256"] != ref.content_sha256
                or record["stored_sha256"] not in (None, ref.content_sha256)
                or not _available(fields, day)
            ):
                return False
            library.source_view(ref.path, data, fields)
        except LibraryError:
            return False
    return True


def _pattern(name):
    # As in #524, ASCII identifiers have boundaries. Chinese names can be adjacent.
    left = r"(?<![A-Za-z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
    right = r"(?![A-Za-z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
    return re.compile(left + re.escape(name) + right, re.IGNORECASE)


def _matches(pattern, line):
    start = 0
    while match := pattern.search(line, start):
        yield match
        start = match.start() + 1


def _hit(ref, number, line, match, **evidence):
    start, end = match.span()
    return Mention(
        ref,
        match.group(),
        number,
        start + 1,
        end + 1,
        line[max(0, start - 64) : end + 64],
        min(start, 64),
        **evidence,
    )


def _passage(source, citation):
    """A normalized citation can verify without identifying a unique literal passage."""
    lines = split_lines(source.body)
    first, last = citation.start_line, citation.end_line
    if source.page_of_line and source.page_of_line(first) != source.page_of_line(last):
        return None, "cross_page"
    block = "\n".join(lines[first - 1 : last])
    normalized = "".join(normalize(line) for line in lines[first - 1 : last])
    target = normalize(citation.quote)
    at = normalized.find(target)
    if at >= 0 and normalized.find(target, at + 1) >= 0:
        return None, "ambiguous_quote"
    at = block.find(citation.quote)
    if at < 0:
        return None, "quote_not_literal"
    number = first + block.count("\n", 0, at)
    column = at - block.rfind("\n", 0, at) - 1
    return (number, lines[number - 1], column, column + len(citation.quote)), None


def _inside(name, passage):
    _, line, start, end = passage
    for match in _matches(_pattern(name), line):
        if start <= match.start() and match.end() <= end:
            yield match


def _roles(path, row, index, passages, hits, failures):
    for role, other in (("subject", "object"), ("object", "subject")):
        name = row[role]
        candidates = {}
        reason = "name_not_found"
        if not name.strip() or name.casefold() == row[other].casefold():
            reason = "ambiguous_role"
        else:
            for key in row["evidence"]:
                ref, passage = passages[key]
                number, line, _, _ = passage
                for match in _inside(name, passage):
                    if len(row[other]) > len(name) and any(
                        m.start() <= match.start() and match.end() <= m.end()
                        for m in _inside(row[other], passage)
                    ):
                        continue
                    hit = _hit(
                        ref,
                        number,
                        line,
                        match,
                        article=path,
                        citation=key,
                        role=role,
                        entity_type=row[role + "_type"],
                        relation=index,
                    )
                    candidates.setdefault((ref, number, hit.column), hit)
        if len(candidates) == 1:
            hits.append(next(iter(candidates.values())))
        else:
            for key in row["evidence"]:
                ref, _ = passages[key]
                failures.append(
                    Unlocated(ref.path, "ambiguous_role" if candidates else reason, path, key, role)
                )


def _article(library, path, article, records, sources, hits, failures, *, pending=False, incomplete=None):
    check = verify_article(article, lambda p: sources[p][1] if p in sources else None)
    if not check.ok:
        failures.extend(Unlocated(path, error.code, path, error.key) for error in check.errors)
        for item in check.checks:
            if not item.ok:
                cite = item.citation
                failures.append(Unlocated(cite.path, item.code, path, cite.key))
        return
    # Accepted writes have no Git history until the same publication commits them.
    changed = False if pending else compiled_sources_changed(library, path, article, records)
    if changed is not False:
        failures.append(Unlocated(path, "stale_article" if changed else "unverified_history", path))
        return
    passages = {}
    keys = {c.key for c in article.citations}
    for cite in article.citations:
        ref, source = sources[cite.path]
        passage, reason = _passage(source, cite)
        if reason:
            failures.append(Unlocated(cite.path, reason, path, cite.key))
        else:
            passages[cite.key] = ref, passage

    start = len(hits)
    aliases = article.frontmatter.get("aliases")
    if isinstance(aliases, list):
        for name in dict.fromkeys(a for a in aliases if isinstance(a, str) and a.strip()):
            for key, (ref, passage) in passages.items():
                number, line, _, _ = passage
                for match in _inside(name, passage):
                    hits.append(_hit(ref, number, line, match, article=path, citation=key))

    for index, row in enumerate(relations_of(article.frontmatter)):
        _, errors, _ = check_relations([row], keys, set())
        if errors:
            failures.append(Unlocated(path, "relation-invalid", path, errors[0]["key"]))
        elif all(key in passages for key in row["evidence"]):
            _roles(path, row, index, passages, hits, failures)
    if incomplete is not None:
        # Compare with the verified raw line, not the quote or the 64-character window.
        for hit in hits[start:]:
            _, (_, line, _, _) = passages[hit.citation]
            if hit.context != line:
                incomplete.add(hit)


def library_mentions(
    library: DiskLibrary, name: str | None = None, *, approved: Collection[SourceRef] | None = None
) -> tuple[list[Mention], list[Unlocated]]:
    """Read cited aliases and relation endpoints. Supplying a name also searches raw text directly.

    None for approved means the ordinary personal library's current sources. A restricted round
    supplies its exact approved source snapshots, including an empty collection for no sources.
    """
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("name must be nonempty text")
    return _mentions(library, name, approved, {})


def _mentions(library, name, approved, pending, *, incomplete=None, current_sources=None):
    hits, failures, sources = [], [], {}
    pattern = _pattern(name) if name is not None else None
    with library.locked():
        day = today()
        versions = library.source_versions()
        revision = library.revision()
        unreadable = []
        records = {}
        for listed in library.sources(unreadable=unreadable):
            path = listed["path"]
            try:
                data = library.read_bytes(path)
                record = library.record_from_bytes(path, data)
            except LibraryError as error:
                failures.append(Unlocated(path, error.reason))
                continue
            records[path] = record
            ref = SourceRef(
                library.wiki_id,
                record["source_id"],
                versions.get(path, revision),
                record["content_sha256"],
                path,
            )
            if not _available(record["frontmatter"], day):
                failures.append(Unlocated(path, "not_current"))
                continue
            if approved is not None and ref not in approved:
                failures.append(Unlocated(path, "not_approved"))
                continue
            if record["stored_sha256"] not in (None, ref.content_sha256):
                failures.append(Unlocated(path, "content_hash_mismatch"))
                continue
            try:
                source = library.source_view(path, data, record["frontmatter"])
            except LibraryError as error:
                failures.append(Unlocated(path, error.reason))
                continue
            sources[path] = ref, source
            if current_sources is not None:
                current_sources.add(ref)
            if pattern is not None:
                for number, line in enumerate(split_lines(source.body), 1):
                    hits.extend(_hit(ref, number, line, m) for m in _matches(pattern, line))
        statuses = {path: record["status"] for path, record in records.items()}
        paths = {record["path"] for record in library.articles(unreadable=unreadable)}
        for path in sorted(paths | pending.keys()):
            if path in pending and pending[path] is None:
                continue
            try:
                data = pending[path] if path in pending else library.read_bytes(path)
                article = parse_article(data.decode(), posixpath.dirname(path))
            except (LibraryError, UnicodeDecodeError, CitationError, FrontmatterError):
                failures.append(Unlocated(path, "invalid_article", path))
                continue
            fields = article.frontmatter
            if (
                not _available(fields, day)
                or str(fields.get("lore_needs_recompile")).lower() == "true"
                or stale_sources_changed(fields, article.sources_section, statuses)
            ):
                failures.append(Unlocated(path, "stale_article", path))
                continue
            _article(
                library,
                path,
                article,
                records,
                sources,
                hits,
                failures,
                pending=path in pending,
                incomplete=incomplete,
            )
        failures.extend(Unlocated(path, "unreadable") for path in unreadable)
    return hits, failures
