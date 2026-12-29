"""Evidence for one supplied collision name, before the build flattens relations into text."""

import re
from datetime import date

from lore_library.citations import split_lines
from lore_library.files_relations import check_relations, relations_of


def valid_on(fields, day):
    if fields.get("lore_status", "current") != "current":
        return False
    first, last = fields.get("lore_valid_from"), fields.get("lore_valid_until")
    try:
        return (not first or date.fromisoformat(first) <= day) and (
            not last or day <= date.fromisoformat(last)
        )
    except (TypeError, ValueError):
        return False


def _reference(mapping):
    return {
        key: mapping[key]
        for key in ("network_id", "library_id", "source_id", "path", "version", "content_sha256")
    }


def _pattern(name):
    # Do not locate "AI" inside "MAIL". Keep literal Unicode character positions.
    left = r"(?<![A-Za-z0-9_])" if name[0].isascii() and name[0].isalnum() else ""
    right = r"(?![A-Za-z0-9_])" if name[-1].isascii() and name[-1].isalnum() else ""
    return re.compile(left + re.escape(name) + right, re.IGNORECASE)


def _matches(pattern, line, start=0):
    # Two overlapping occurrences still make the endpoint ambiguous.
    while match := pattern.search(line, start):
        yield match
        start = match.start() + 1


def _mention(ref, number, line, match):
    """Body line and half-open columns are one-based. Context offsets are zero-based."""
    start, end = match.span()
    return {
        **ref,
        "name": match.group(),
        "line": number,
        "column": start + 1,
        "end_column": end + 1,
        "context": line[max(0, start - 64) : end + 64],
        "context_offset": min(start, 64),
    }


def _locate(name, other, evidence, lines):
    """Require one literal position across all the verified quotes, never assign by order."""
    if not name.strip() or name.casefold() == other.casefold():
        return None
    pattern = _pattern(name)
    found = None
    keys = []
    for ref, cite in evidence:
        if not pattern.search(cite.quote):
            continue
        body = lines[cite.path]
        block = "\n".join(body[cite.start_line - 1 : cite.end_line])
        at = block.find(cite.quote)
        if at < 0 or block.find(cite.quote, at + 1) >= 0:
            return None
        number = cite.start_line + block.count("\n", 0, at)
        line = body[number - 1]
        col = at - block.rfind("\n", 0, at) - 1
        for match in _matches(pattern, line, col):
            if match.end() > col + len(cite.quote):
                break
            if len(other) > len(name) and any(
                m.start() <= match.start() and match.end() <= m.end() for m in _matches(_pattern(other), line)
            ):
                continue
            hit = _mention(ref, number, line, match)
            if found is not None and found != hit:
                return None
            found = hit
            keys.append(cite.key)
    if found:
        return found, keys
    return None


def library_mentions(name, mappings, raw, articles, revision, day):
    """Keep raw hits even when there is no verified relation or its role cannot be located."""
    lines = {path: split_lines(body) for path, body in raw.items()}
    refs = {path: _reference(mapping) for path, mapping in mappings.items()}
    # A build can enumerate verified roles without a caller-supplied search term.
    pattern = _pattern(name) if name is not None else None
    hits = [
        _mention(refs[path], number, line, match)
        for path, body in lines.items()
        if pattern is not None
        for number, line in enumerate(body, 1)
        for match in _matches(pattern, line)
    ]
    pairs = []
    for path, (article, digest) in articles.items():
        fields = article.frontmatter
        if not valid_on(fields, day) or str(fields.get("lore_needs_recompile")).lower() == "true":
            continue
        citations = {c.key: c for c in article.citations}
        for position, row in enumerate(relations_of(fields)):
            if name is not None and name.casefold() not in (
                row.get("subject", "").casefold(),
                row.get("object", "").casefold(),
            ):
                continue
            _, errors, _ = check_relations([row], citations, set())
            if errors:
                continue
            evidence = [(refs[citations[k].path], citations[k]) for k in row["evidence"]]
            pair = {
                "article": path,
                "article_version": revision,
                "article_sha256": digest,
                "position": position,
                "verb": row["verb"],
                **{key: row[key] for key in ("qualifiers", "value", "unit", "note") if key in row},
                "evidence": [
                    {
                        **ref,
                        "citation": cite.key,
                        "start_line": cite.start_line,
                        "end_line": cite.end_line,
                        "quote": cite.quote,
                    }
                    for ref, cite in evidence
                ],
            }
            for role, other in (("subject", "object"), ("object", "subject")):
                location = _locate(row[role], row[other], evidence, lines)
                hit, keys = location or (None, [])
                pair[role] = {
                    "name": row[role],
                    "type": row[role + "_type"],
                    "role": role,
                    "status": "located" if hit else "undetermined",
                    "mention": hit,
                    "citations": keys,
                }
            pairs.append(pair)
    return hits, pairs
