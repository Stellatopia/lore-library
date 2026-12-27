"""The versions of a source (LL-L8a-1 #147): expire, reinstate, change validity, and read history.

Each of the three changes is one commit of the library (``expire``, ``reinstate``, ``validity``):
it changes the front matter of the raw file only, never its body, so the line numbers do not move
and existing citations still verify. Articles that cite the source get ``lore_needs_recompile:
"true"`` in their front matter; nothing is compiled here. The two history routes read commits and
the file at one commit through ``LibraryGit`` without changing Git.
"""

import json
import posixpath
import re
from contextlib import contextmanager
from datetime import date

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from lore_library import frontmatter
from lore_library.citations import (
    DEFINITION_START,
    FENCE,
    HEADING,
    LINK,
    MARKER,
    SOURCES,
    CitationError,
    parse_article,
    resolve_path,
    verify_article,
)
from lore_library.clock import today
from lore_library.files_api import integer, invalid, network_service, opened_library, said
from lore_library.files_compile import remove_links_to_deleted
from lore_library.files_relations import RELATIONS_FILE
from lore_library.files_source_reading import discard_reading
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import ARTICLE_CATEGORIES, LORE, WIKI, DiskLibrary
from lore_library.library_git import LibraryError
from lore_library.network.page_runtime import network_runtime
from lore_library.network.service import NetworkError
from lore_library.problems import Problem
from lore_library.runtime_locks import try_acquire

ITEM = "/v1/libraries/{library_id}"
SOURCE_ITEM = ITEM + "/sources/{source_id}"
EXPIRE = SOURCE_ITEM + "/expire"
REINSTATE = SOURCE_ITEM + "/reinstate"
REMOVE = SOURCE_ITEM + "/remove"
HISTORY = ITEM + "/history"
HISTORY_REVISION = HISTORY + "/{revision}"

DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
SOURCE_ID = re.compile(r"[0-9a-f]{64}")
HEX_COMMIT = re.compile(r"[0-9a-fA-F]{4,40}")
BUSY_DETAIL = "一个编译或提问正在进行，等它结束再试"
CURRENT_PAST_DETAIL = "现行的来源不能已经过了有效期，要它过期用 `expire`"
# An article of one of the three categories lies two levels below the library root, so its
# directory resolves relative footnote paths the same way whichever category it is in.
ARTICLE_DIR = f"{WIKI}/references"
LIST_ITEM = re.compile(r"^(?P<indent>[ \t]*)(?:[-*+]|[0-9]+[.)])[ \t]")


@contextmanager
def _model_lock():
    """The ``model`` lock of the running service, with the detail this route answers when busy."""
    try:
        with try_acquire("model"):
            yield
    except Problem as error:
        if error.kind == "runtime-busy":
            raise Problem("runtime-busy", detail=BUSY_DETAIL) from None
        raise


# -- what a request says -------------------------------------------------------------------------


async def _body(request: Request, allowed: set[str]) -> dict:
    """The JSON object of the body: every field outside ``allowed`` is 422. An empty body is ``{}``."""
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media not in ("", "application/json"):
        raise invalid()
    raw = await request.body()
    if not raw:
        return {}
    try:
        values = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Problem("malformed-json") from None
    if not isinstance(values, dict) or set(values) - allowed:
        raise invalid()
    return values


def _date(value) -> str:
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise invalid()
    try:
        date.fromisoformat(value)
    except ValueError:
        raise invalid() from None
    return value


def _reason(value) -> str:
    if not isinstance(value, str):
        raise invalid()
    text = value.strip()
    if not 1 <= len(text) <= 500:
        raise invalid()
    return text


def _source_id(value) -> str:
    if not isinstance(value, str) or not SOURCE_ID.fullmatch(value):
        raise invalid()
    return value


# -- what the files say --------------------------------------------------------------------------


def _text_of(library, path) -> str:
    return library.read_bytes(path).decode("utf-8")


def _fields_of(text):
    return frontmatter.load(frontmatter.split(text)[0])


def _supersedes_of(fields) -> list[str]:
    value = fields.get("lore_supersedes")
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str) and value:
        return [value]
    return []


def _mentions(fields, source_path) -> bool:
    sources = fields.get("sources")
    if isinstance(sources, list):
        return source_path in sources
    return sources == source_path


def _mark_articles(library, source_path) -> tuple[dict, list[str], list[str]]:
    """``(changes, affected, warnings)`` of the articles that cite ``source_path``.

    Articles below ``wiki/concepts``, ``topics`` and ``references`` get ``lore_needs_recompile``;
    the others are left alone and said in ``warnings``, as are articles whose front matter cannot
    be read. TODO(主路径外): a symbolic link in wiki/ is followed here without a check.
    """
    changes, affected, warnings = {}, [], []
    wiki = library.path / WIKI
    for category in ARTICLE_CATEGORIES:
        directory = wiki / category
        if not directory.is_dir():
            continue
        for file in sorted(directory.glob("*.md")):
            if file.name == "_index.md":
                continue
            path = f"{WIKI}/{category}/{file.name}"
            try:
                text = _text_of(library, path)
                fields = _fields_of(text)
            except (LibraryError, UnicodeDecodeError, FrontmatterError):
                warnings.append(f"{path}: skipped, its front matter cannot be read")
                continue
            if not _mentions(fields, source_path):
                continue
            marked = frontmatter.replace(text, {"lore_needs_recompile": "true"})
            if marked != text:
                changes[path] = marked.encode("utf-8")
                affected.append(path)
    if wiki.is_dir():
        for directory in sorted(path for path in wiki.iterdir() if path.is_dir()):
            if directory.name in ARTICLE_CATEGORIES:
                continue
            for file in sorted(directory.glob("*.md")):
                if file.name == "_index.md":
                    continue
                path = f"{WIKI}/{directory.name}/{file.name}"
                try:
                    fields = _fields_of(_text_of(library, path))
                except (LibraryError, UnicodeDecodeError, FrontmatterError):
                    continue
                if _mentions(fields, source_path):
                    warnings.append(
                        f"{path}: not marked, it is outside wiki/concepts, wiki/topics and wiki/references"
                    )
    return changes, affected, warnings


def _with_relations(request, library, changes, warnings):
    """``changes`` with the rebuilt ``lore/relations.jsonl`` added. The rebuild is never allowed
    to fail the operation, LL-187 #187: a broken article is said in ``warnings``, another error
    costs the relations file of this one apply, and the operation goes through all the same."""
    hooks = request.app.state.hooks
    if hooks is None:
        return changes
    skipped: list = []
    try:
        relations = hooks.relations_bytes(library, changes, skipped=skipped)
    except Exception as error:
        warnings.append(f"lore/relations.jsonl: not rebuilt this time, {error}")
        return changes
    warnings.extend(f"{path}: skipped, it cannot be parsed" for path in skipped)
    if relations is not None:
        changes[RELATIONS_FILE] = relations
    return changes


def _answer(library, library_id, record, affected, warnings, deleted=(), changed_sources=()) -> dict:
    return {
        "library_id": library_id,
        "revision": library.revision(),
        "source": said(library, library_id, record),
        "affected_articles": sorted(affected),
        "deleted_articles": sorted(deleted),
        "changed_sources": sorted(changed_sources),
        "warnings": warnings,
    }


# -- removing a source from an article (LL-L8a-2 #148) -------------------------------------------


def _is_blank(line: str) -> bool:
    return not line.strip()


def _is_heading(line: str) -> bool:
    return HEADING.fullmatch(line.rstrip()) is not None


def _is_list_start(line: str) -> bool:
    return LIST_ITEM.match(line) is not None


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _is_separator(line: str) -> bool:
    stripped = line.strip()
    return "-" in stripped and re.fullmatch(r"[|\-: ]+", stripped) is not None


def _is_definition(line: str) -> bool:
    return DEFINITION_START.match(line.rstrip()) is not None


def _is_quote(line: str) -> bool:
    return line.startswith(">")


def _is_boundary(line: str) -> bool:
    return (
        _is_blank(line)
        or _is_heading(line)
        or _is_list_start(line)
        or _is_quote(line)
        or _is_definition(line)
    )


def _fence_after(open_fence, line: str):
    marks = FENCE.fullmatch(line)
    if open_fence is None:
        return (marks[1][0], len(marks[1])) if marks else None
    if marks and marks[1][0] == open_fence[0] and len(marks[1]) >= open_fence[1] and not marks[2].strip():
        return None
    return open_fence


def _table_row(lines, body_start: int, index: int) -> bool:
    if "|" not in lines[index]:
        return False
    for above in (index - 1, index - 2):
        if above < body_start or _is_blank(lines[above]):
            break
        if _is_separator(lines[above]):
            return True
    return False


def _quote_block(lines, body_start: int, index: int):
    start = index
    while start - 1 >= body_start and not _is_blank(lines[start - 1]):
        start -= 1
    top = next((line for line in range(start, index + 1) if _is_quote(lines[line])), None)
    if top is None:
        return None
    end = index
    while end + 1 < len(lines) and not _is_blank(lines[end + 1]):
        end += 1
    return top, end


def _list_block(lines, body_start: int, index: int):
    scan = index
    while scan >= body_start and not _is_blank(lines[scan]) and not _is_list_start(lines[scan]):
        scan -= 1
    if scan < body_start or not _is_list_start(lines[scan]):
        return None
    first = scan
    shallowest = _indent_of(lines[first])
    for above in range(first - 1, body_start - 1, -1):
        if _is_blank(lines[above]):
            break
        if _is_list_start(lines[above]) and _indent_of(lines[above]) < shallowest:
            first = above
            shallowest = _indent_of(lines[above])
    end = len(lines) - 1
    for below in range(index + 1, len(lines)):
        if _is_blank(lines[below]):
            end = below - 1
            break
        if _is_list_start(lines[below]) and _indent_of(lines[below]) <= shallowest:
            end = below - 1
            break
        if not _is_list_start(lines[below]) and _indent_of(lines[below]) < shallowest:
            end = below - 1
            break
    return first, max(end, index)


def _paragraph_block(lines, body_start: int, index: int):
    start = body_start
    for above in range(index - 1, body_start - 1, -1):
        if _is_boundary(lines[above]):
            start = above + 1
            break
    end = len(lines) - 1
    for below in range(index + 1, len(lines)):
        if _is_boundary(lines[below]):
            end = below - 1
            break
    return start, max(end, index)


def _heading_marker_lines(lines, body_start: int, keys: set[str]) -> set[int]:
    """The heading lines of the body that carry a marker of ``keys``. ``parse_article`` does not
    list those markers, so they are found here; a heading inside a code fence is not one."""
    found = set()
    fence = None
    for index in range(body_start, len(lines)):
        line = lines[index].rstrip()
        inside = fence is not None
        fence = _fence_after(fence, line)
        if inside or fence is not None:
            continue
        if _is_heading(line) and any(match[1] in keys for match in MARKER.finditer(line)):
            found.add(index)
    return found


def _definition_lines(lines, body_start: int, keys: set[str]) -> set[int]:
    found = set()
    fence = None
    for index in range(body_start, len(lines)):
        line = lines[index].rstrip()
        inside = fence is not None
        fence = _fence_after(fence, line)
        if inside or fence is not None:
            continue
        match = DEFINITION_START.match(line)
        if match and match[1] in keys:
            found.add(index)
    return found


def _sources_line_resolves(line: str, source_path: str) -> bool:
    for match in LINK.finditer(line):
        target = match[1] if match[1] is not None else match[2]
        target = target[: target.rindex("#")] if "#" in target else target
        try:
            if resolve_path(target, ARTICLE_DIR) == source_path:
                return True
        except CitationError:
            continue
    return False


def _without_sources_link(lines: list[str], body_start: int, source_path: str) -> list[str]:
    """The lines with the line of ``## Sources`` naming ``source_path`` taken out; the section
    heading goes too, with its content, when nothing is left in it."""
    heading, section_end = None, len(lines)
    for index in range(body_start, len(lines)):
        heading_match = HEADING.fullmatch(lines[index].rstrip())
        if heading_match is None:
            continue
        title = (heading_match[2] or "").strip() if len(heading_match[1]) == 2 else None
        if title == SOURCES:
            heading = index
            for end in range(index + 1, len(lines)):
                if HEADING.fullmatch(lines[end].rstrip()):
                    section_end = end
                    break
            break
    if heading is None:
        return lines
    content = list(range(heading + 1, section_end))
    matched = {index for index in content if _sources_line_resolves(lines[index], source_path)}
    if not matched:
        return lines
    remaining = [lines[index] for index in content if index not in matched]
    if any(line.strip() for line in remaining):
        return [line for index, line in enumerate(lines) if index not in matched]
    removed = set(range(heading, section_end))
    return [line for index, line in enumerate(lines) if index not in removed]


def remove_source_from_article(text: str, source_path: str) -> str:
    """The article ``text`` with every trace of ``source_path`` taken out (LL-L8a-2 #148).

    A pure function: the article is printed again; the file is read by whoever calls it. The
    footnote keys that name ``source_path`` are ``K``. Body blocks that carry one of them are taken
    out whole: a heading loses only the marker, a table row only its line, a block quote, a list
    item or a paragraph its whole block. The definitions of ``K`` go, the remaining markers keep
    their keys, ``sources`` and ``## Sources`` lose the path, ``lore_relations`` loses the keys of
    ``K`` (a relation left without evidence goes wholly) and the article is flagged
    ``lore_needs_recompile``. An article that names ``source_path`` in ``sources`` but has no
    footnote pointing at it only loses the path in ``sources`` and its line under ``## Sources``.
    An article that does not cite ``source_path`` comes back unchanged. Raises ``CitationError`` or
    ``FrontmatterError`` when the article cannot be read.
    """
    article = parse_article(text, ARTICLE_DIR)
    fields = article.frontmatter
    declared = _mentions(fields, source_path)
    keys = {citation.key for citation in article.citations if citation.path == source_path}
    if not declared and not keys:
        return text
    lines = text.split("\n")
    body_start = article.body_start_line - 1
    updates = {}
    if declared:
        sources = fields.get("sources")
        current = sources if isinstance(sources, list) else [sources] if sources else []
        updates["sources"] = [item for item in current if item != source_path]
    if not keys:
        lines = _without_sources_link(lines, body_start, source_path)
        return frontmatter.replace("\n".join(lines), updates)

    delete = set()
    headings = _heading_marker_lines(lines, body_start, keys)
    for line_number, key in article.markers:
        if key not in keys:
            continue
        index = line_number - 1
        if _is_heading(lines[index]):
            headings.add(index)
            continue
        if _table_row(lines, body_start, index):
            delete.add(index)
            continue
        block = _quote_block(lines, body_start, index)
        if block is None:
            block = _list_block(lines, body_start, index)
        if block is None:
            block = _paragraph_block(lines, body_start, index)
        delete.update(range(block[0], block[1] + 1))
    delete |= _definition_lines(lines, body_start, keys)
    kept = []
    for index, line in enumerate(lines):
        if index in delete:
            continue
        if index in headings:
            line = MARKER.sub(lambda match: "" if match[1] in keys else match[0], line)
        kept.append(line)
    kept = _without_sources_link(kept, body_start, source_path)

    relations = fields.get("lore_relations")
    if isinstance(relations, list):
        remaining_relations, changed = [], False
        for relation in relations:
            if not isinstance(relation, dict):
                remaining_relations.append(relation)
                continue
            evidence = relation.get("evidence")
            if not isinstance(evidence, str) or not evidence:
                remaining_relations.append(relation)
                continue
            evidence_keys = [key for key in evidence.split(",") if key]
            kept_keys = [key for key in evidence_keys if key not in keys]
            if len(kept_keys) == len(evidence_keys):
                remaining_relations.append(relation)
                continue
            changed = True
            if kept_keys:
                remaining_relations.append({**relation, "evidence": ",".join(kept_keys)})
        if changed:
            updates["lore_relations"] = remaining_relations or None
    updates["lore_needs_recompile"] = "true"
    return frontmatter.replace("\n".join(kept), updates)


# -- the routes: expire, reinstate, PATCH --------------------------------------------------------


@contextmanager
def _locked_source(library, source_id):
    """Yield ``(record, data, fields)`` of ``source_id`` with the model lock held and the library
    synced. The read before the lock answers 404/422 before it is taken; it is reused when
    ``sync`` commits nothing, and read once more only when ``sync`` changed the revision."""
    seen = library.revision()
    read = library.record_and_bytes(source_id)
    with _model_lock():
        if library.sync() != seen:
            read = library.record_and_bytes(source_id)
        yield read


versions_router = APIRouter()


@versions_router.post(EXPIRE, operation_id="expireSource")
async def expire_source(
    request: Request,
    library_id: str,
    source_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """Mark a current source expired, or superseded by another current source, in one commit."""
    values = await _body(request, {"replaced_by", "valid_until", "reason"})
    replaced_by = values.get("replaced_by")
    if "replaced_by" in values:
        replaced_by = _source_id(replaced_by)
    valid_until = _date(values["valid_until"]) if "valid_until" in values else None
    reason = _reason(values["reason"]) if "reason" in values else None
    return await run_in_threadpool(
        expire_source_with,
        request,
        library_id,
        source_id,
        library,
        replaced_by=replaced_by,
        valid_until=valid_until,
        reason=reason,
    )


def _cleanup_source(request, result):
    """The personal commit stands even if its network copies cannot be cleaned yet."""
    runtime = network_runtime(request)
    if runtime is not None:
        if runtime.index is None:
            result["warnings"].append("知识网索引未配置，未清理索引副本")
        else:
            try:
                result["warnings"].extend(runtime.index.cleanup_source(result))
            except (LibraryError, NetworkError, psycopg.Error):
                result["warnings"].append("知识网索引清理未完成，请重试")
    return result


def expire_source_with(
    request, library_id, source_id, library, *, replaced_by=None, valid_until=None, reason=None
) -> dict:
    """Expire or supersede the source, from values that are already checked."""
    with _locked_source(library, source_id) as (record, data, fields):
        path = record["path"]
        status = record["status"]
        if status != "current":
            raise Problem("invalid-source-state", detail=status)
        target = None
        if replaced_by is not None:
            if replaced_by == source_id:
                raise invalid()
            target, target_data, _ = library.record_and_bytes(replaced_by)
            if target["status"] != "current":
                raise Problem("invalid-source-state", detail=target["status"])
        valid_from = fields.get("lore_valid_from")
        if valid_until is not None and isinstance(valid_from, str) and valid_until < valid_from:
            raise invalid()
        text = data.decode("utf-8")
        updates = {"lore_status": "superseded" if replaced_by else "expired"}
        if replaced_by:
            updates["lore_superseded_by"] = replaced_by
        if valid_until is not None:
            updates["lore_valid_until"] = valid_until
        if reason is not None:
            updates["lore_reason"] = reason
        changes = {path: frontmatter.replace(text, updates).encode("utf-8")}
        if target is not None:
            supersedes = _supersedes_of(target["frontmatter"])
            if source_id not in supersedes:
                supersedes.append(source_id)
                target_text = target_data.decode("utf-8")
                changes[target["path"]] = frontmatter.replace(
                    target_text, {"lore_supersedes": supersedes}
                ).encode("utf-8")
        marked, affected, warnings = _mark_articles(library, path)
        changes.update(marked)
        clean_reason = reason.replace("\n", " ") if reason is not None else None
        summary = f"{path} superseded by {target['path']}" if target else f"{path} expired"
        if valid_until is not None:
            summary += f" until {valid_until}"
        if clean_reason is not None:
            summary += f": {clean_reason}"
        discard_reading(library, source_id)
        library.apply(_with_relations(request, library, changes, warnings), "expire", summary)
        result = _answer(
            library, library_id, library.record_from_bytes(path, changes[path]), affected, warnings
        )
    return _cleanup_source(request, result)


@versions_router.post(REINSTATE, operation_id="reinstateSource")
async def reinstate_source(
    request: Request,
    library_id: str,
    source_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """Bring an expired or superseded source back to current in one commit."""
    values = await _body(request, set())
    if values:
        raise invalid()
    return reinstate_source_with(request, library_id, source_id, library)


def reinstate_source_with(request, library_id, source_id, library) -> dict:
    """Bring the source back to current, from values that are already checked."""
    with library.locked(), _locked_source(library, source_id) as (record, data, fields):
        path = record["path"]
        status = record["status"]
        if status == "current":
            raise Problem("invalid-source-state", detail=status)
        text = data.decode("utf-8")
        updates = {"lore_status": "current", "lore_superseded_by": None, "lore_reason": None}
        valid_until = fields.get("lore_valid_until")
        if isinstance(valid_until, str) and valid_until < today().isoformat():
            updates["lore_valid_until"] = None
        changes = {path: frontmatter.replace(text, updates).encode("utf-8")}
        warnings = []
        superseded_by = fields.get("lore_superseded_by")
        if status == "superseded" and isinstance(superseded_by, str):
            try:
                target, target_data, _ = library.record_and_bytes(superseded_by)
            except LibraryError as error:
                if error.reason != "source-not-found":
                    raise
                warnings.append(f"{superseded_by}: the source that superseded it is gone; skipped")
            else:
                supersedes = _supersedes_of(target["frontmatter"])
                if source_id in supersedes:
                    supersedes = [item for item in supersedes if item != source_id]
                    target_text = target_data.decode("utf-8")
                    changes[target["path"]] = frontmatter.replace(
                        target_text, {"lore_supersedes": supersedes}
                    ).encode("utf-8")
        marked, affected, article_warnings = _mark_articles(library, path)
        changes.update(marked)
        warnings += article_warnings
        restored = library.record_from_bytes(path, changes[path])
        service = network_service(request)
        changes = _with_relations(request, library, changes, warnings)
        release = service.prepare_reinstatement(library_id, library, restored) if service else None
        library.apply(changes, "reinstate", f"{path} reinstated")
        result = _answer(library, library_id, restored, affected, warnings)
    if release:
        from lore_library.network.page_runtime import network_runtime

        network_runtime(request).update_activated(release)
    return result


@versions_router.patch(SOURCE_ITEM, operation_id="updateSourceValidity")
async def update_source_validity(
    request: Request,
    library_id: str,
    source_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """Change the validity dates and the reason of a source, in any state, in one commit."""
    values = await _body(request, {"valid_from", "valid_until", "reason"})
    if not values:
        raise invalid()
    parsed = {}
    if "valid_from" in values:
        parsed["valid_from"] = None if values["valid_from"] is None else _date(values["valid_from"])
    if "valid_until" in values:
        parsed["valid_until"] = None if values["valid_until"] is None else _date(values["valid_until"])
    if "reason" in values:
        parsed["reason"] = None if values["reason"] is None else _reason(values["reason"])
    return update_source_validity_with(request, library_id, source_id, library, parsed)


def update_source_validity_with(request, library_id, source_id, library, parsed: dict) -> dict:
    """Change the validity of the source, from values that are already checked. ``parsed`` holds
    only the fields the request gave; a ``None`` value deletes the field. An empty ``parsed`` is
    422, as an empty request body is."""
    if not parsed:
        raise invalid()
    with _locked_source(library, source_id) as (record, data, fields):
        path = record["path"]
        old = {
            "valid_from": fields.get("lore_valid_from") or None,
            "valid_until": fields.get("lore_valid_until") or None,
            "reason": fields.get("lore_reason") or None,
        }
        final = {**old, **parsed}
        if final["valid_from"] and final["valid_until"] and final["valid_from"] > final["valid_until"]:
            raise invalid()
        if (
            record["status"] == "current"
            and final["valid_until"] is not None
            and final["valid_until"] < today().isoformat()
        ):
            raise Problem("invalid-input", detail=CURRENT_PAST_DETAIL)
        if final == old:
            warnings = []
            return _answer(library, library_id, record, [], warnings)
        text = data.decode("utf-8")
        keys = {"valid_from": "lore_valid_from", "valid_until": "lore_valid_until", "reason": "lore_reason"}
        updates = {keys[name]: value for name, value in parsed.items()}
        changes = {path: frontmatter.replace(text, updates).encode("utf-8")}
        marked, affected, warnings = _mark_articles(library, path)
        changes.update(marked)
        shown_reason = (
            '"' + final["reason"].replace("\n", " ") + '"' if final["reason"] is not None else "none"
        )
        summary = (
            f"{path} validity: valid_from {final['valid_from'] or 'none'}, "
            f"valid_until {final['valid_until'] or 'none'}, reason {shown_reason}"
        )
        discard_reading(library, source_id)
        library.apply(_with_relations(request, library, changes, warnings), "validity", summary)
        return _answer(
            library, library_id, library.record_from_bytes(path, changes[path]), affected, warnings
        )


# -- the route: remove (LL-L8a-2 #148) ----------------------------------------------------------


def _failures_of(check) -> set[tuple[str, str | None]]:
    failures = {(failure.code, failure.citation.key) for failure in check.checks if not failure.ok}
    failures |= {(error.code, error.key) for error in check.errors}
    return failures


def _failure_sentence(failure: tuple[str, str | None]) -> str:
    code, key = failure
    if key:
        return f"改完以后 {key} 核对不过（{code}）"
    return f"改完以后整篇检查不过（{code}）"


def _load_of(library, removed_path):
    def load(path):
        if path == removed_path:
            return None
        try:
            return library.raw_source(path)
        except LibraryError:
            return None

    return load


def _final_successor(library, source_id: str, fields: dict):
    """The current source the removed source ends up superseded by, following ``lore_superseded_by``
    at most three times, or None."""
    seen = {source_id}
    target = fields.get("lore_superseded_by")
    current = None
    for _ in range(3):
        if not isinstance(target, str) or not target or target in seen:
            return None
        seen.add(target)
        try:
            current = library.record(target)
        except LibraryError as error:
            if error.reason == "source-not-found":
                return None
            raise
        if current["status"] == "current":
            return current
        if current["status"] != "superseded":
            return None
        target = current["frontmatter"].get("lore_superseded_by")
    return None


def _supersession_changes(library, source_id: str, fields: dict, warnings: list[str]):
    """``(changes, changed_paths)`` for the sources the removed source superseded."""
    texts: dict[str, str] = {}

    def put(path, text, updates):
        current = texts.get(path, text)
        replaced = frontmatter.replace(current, updates)
        if replaced != current:
            texts[path] = replaced

    supersedes = _supersedes_of(fields)
    if not supersedes:
        return {}, []
    final = _final_successor(library, source_id, fields)
    for old_id in supersedes:
        if old_id == source_id:
            continue
        try:
            old = library.record(old_id)
        except LibraryError as error:
            if error.reason not in ("source-not-found", "invalid-source-file"):
                raise
            warnings.append(f"{old_id}: the source it superseded is gone; skipped")
            continue
        old_text = _text_of(library, old["path"])
        if final is None:
            put(old["path"], old_text, {"lore_status": "expired", "lore_superseded_by": None})
            continue
        put(old["path"], old_text, {"lore_superseded_by": final["source_id"]})
        final_text = texts.get(final["path"])
        if final_text is None:
            final_text = _text_of(library, final["path"])
        current_supersedes = _supersedes_of(_fields_of(final_text))
        replaced_supersedes = []
        for item in current_supersedes:
            if item == source_id:
                if old["source_id"] not in replaced_supersedes:
                    replaced_supersedes.append(old["source_id"])
            elif item not in replaced_supersedes:
                replaced_supersedes.append(item)
        if source_id not in current_supersedes and old["source_id"] not in replaced_supersedes:
            replaced_supersedes.append(old["source_id"])
        put(final["path"], final_text, {"lore_supersedes": replaced_supersedes})
    changes = {path: text.encode("utf-8") for path, text in texts.items()}
    return changes, sorted(texts)


def _remove_articles(library, source_path: str):
    """``(changes, affected, deleted, warnings)`` of the articles around removing ``source_path``.

    Raises ``Problem('remove-blocked')`` when an article cannot be rewritten or the check after
    the rewrite fails in a way it did not fail before."""
    wiki = library.path / WIKI
    candidates, warnings = [], []
    for category in ARTICLE_CATEGORIES:
        directory = wiki / category
        if not directory.is_dir():
            continue
        for file in sorted(directory.glob("*.md")):
            if file.name == "_index.md":
                continue
            path = f"{WIKI}/{category}/{file.name}"
            try:
                text = _text_of(library, path)
                fields = _fields_of(text)
            except (LibraryError, UnicodeDecodeError, FrontmatterError):
                warnings.append(f"{path}: skipped, its front matter cannot be read")
                continue
            candidates.append((path, text, fields))
    if wiki.is_dir():
        for directory in sorted(path for path in wiki.iterdir() if path.is_dir()):
            if directory.name in ARTICLE_CATEGORIES:
                continue
            for file in sorted(directory.glob("*.md")):
                if file.name == "_index.md":
                    continue
                path = f"{WIKI}/{directory.name}/{file.name}"
                try:
                    fields = _fields_of(_text_of(library, path))
                except (LibraryError, UnicodeDecodeError, FrontmatterError):
                    continue
                if _mentions(fields, source_path):
                    warnings.append(
                        f"{path}: not changed, it is outside wiki/concepts, wiki/topics and wiki/references"
                    )

    before_articles, parse_errors = {}, {}
    for path, text, _fields in candidates:
        try:
            before_articles[path] = parse_article(text, posixpath.dirname(path))
        except (CitationError, FrontmatterError) as error:
            parse_errors[path] = error

    blocked = {}
    edited, deleted, deleted_slugs = {}, [], set()
    for path, text, fields in candidates:
        if not _mentions(fields, source_path):
            continue
        sources = fields.get("sources")
        current = (
            sources
            if isinstance(sources, list)
            else [sources]
            if isinstance(sources, str) and sources
            else []
        )
        remaining = [item for item in current if item != source_path]
        if not remaining:
            deleted.append(path)
            deleted_slugs.add(posixpath.splitext(posixpath.basename(path))[0])
            continue
        if path in parse_errors or path not in before_articles:
            error = parse_errors.get(path)
            blocked.setdefault(path, []).append(f"改不了（{error}）")
            continue
        try:
            new_text = remove_source_from_article(text, source_path)
        except (CitationError, FrontmatterError) as error:
            blocked.setdefault(path, []).append(f"改不了（{error}）")
            continue
        if new_text != text:
            edited[path] = new_text

    modified = dict(edited)
    if deleted_slugs:
        for path, text, _fields in candidates:
            if path in deleted or path in parse_errors or path not in before_articles:
                continue
            base = modified.get(path, text)
            cleaned = remove_links_to_deleted(base, deleted_slugs)
            if cleaned != base:
                modified[path] = cleaned

    def load_before(path):
        return _raw_or_none(library, path)

    load_after = _load_of(library, source_path)
    for path in sorted(modified):
        new_text = modified[path]
        try:
            after_article = parse_article(new_text, posixpath.dirname(path))
        except (CitationError, FrontmatterError) as error:
            blocked.setdefault(path, []).append(f"改不了（{error}）")
            continue
        before_article = before_articles.get(path)
        if before_article is None:
            blocked.setdefault(path, []).append("改不了（the article cannot be read）")
            continue
        before_failures = _failures_of(verify_article(before_article, load_before))
        after_failures = _failures_of(verify_article(after_article, load_after))
        new_failures = after_failures - before_failures
        if new_failures:
            for failure in sorted(new_failures, key=lambda item: (item[0], item[1] or "")):
                blocked.setdefault(path, []).append(_failure_sentence(failure))
        elif before_failures:
            said_failures = ", ".join(
                f"{code}" + (f" {key}" if key else "")
                for code, key in sorted(before_failures, key=lambda item: (item[0], item[1] or ""))
            )
            warnings.append(f"{path}: already failed before the removal: {said_failures}")

    if blocked:
        entries = [f"{path}: {'，'.join(blocked[path])}" for path in sorted(blocked)]
        count = len(blocked)
        noun = "article" if count == 1 else "articles"
        raise Problem("remove-blocked", detail=f"remove blocked by {count} {noun}: {'；'.join(entries)}")

    changes = {}
    for path in deleted:
        changes[path] = None
    for path, new_text in modified.items():
        changes[path] = new_text.encode("utf-8")
    affected = []
    for path in modified:
        article = before_articles.get(path)
        if article is not None and path in edited:
            if any(citation.path == source_path for citation in article.citations):
                affected.append(path)
    return changes, affected, deleted, warnings


def _raw_or_none(library, path):
    try:
        return library.raw_source(path)
    except LibraryError:
        return None


def _sidefiles(library, source_path: str, fields: dict) -> dict[str, None]:
    """The original of a PDF or HTML source and its position map, to delete with the raw file; files
    that are not there are left out."""
    kind_of = fields.get("lore_format")
    if kind_of not in ("pdf", "html"):
        return {}
    candidates = []
    digest = fields.get("lore_sha256")
    if isinstance(digest, str) and digest:
        candidates.append(f"{LORE}/originals/{digest}.{kind_of}")
    name = source_path.rsplit("/", 1)[-1].removesuffix(".md")
    kind = source_path.split("/")[1]
    candidates.append(f"{LORE}/sources/{kind}/{name}.json")
    found = {}
    for path in candidates:
        try:
            library.read_bytes(path)
        except LibraryError:
            continue
        found[path] = None
    return found


@versions_router.post(REMOVE, operation_id="removeSource")
async def remove_source(
    request: Request,
    library_id: str,
    source_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    """Remove a source from the library in one commit: its raw file, and the traces of it in the
    articles. Nothing is committed when an article cannot be rewritten or its check gets worse."""
    values = await _body(request, {"reason"})
    reason = _reason(values["reason"]) if "reason" in values else None
    return await run_in_threadpool(remove_source_with, request, library_id, source_id, library, reason=reason)


def remove_source_with(request, library_id, source_id, library, *, reason=None) -> dict:
    """Remove the source, from values that are already checked."""
    with _locked_source(library, source_id) as (record, _data, fields):
        path = record["path"]
        changes, affected, deleted, warnings = _remove_articles(library, path)
        source_changes, changed_sources = _supersession_changes(
            library, record["source_id"], fields, warnings
        )
        changes.update(source_changes)
        changes[path] = None
        changes.update(_sidefiles(library, path, fields))
        summary = f"{path} removed"
        clean_reason = reason.replace("\n", " ") if reason is not None else None
        if clean_reason is not None:
            summary += f": {clean_reason}"
        discard_reading(library, source_id)
        library.apply(_with_relations(request, library, changes, warnings), "remove-source", summary)
        result = _answer(
            library,
            library_id,
            record,
            affected,
            warnings,
            deleted=deleted,
            changed_sources=changed_sources,
        )
    return _cleanup_source(request, result)


# -- the routes: history -------------------------------------------------------------------------


def _path(value) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 1024
        or value.startswith("/")
        or ".." in value.split("/")
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise invalid()
    return value


def history_listing(library: DiskLibrary, path: str, limit: int) -> dict:
    """The commits that changed ``path``, newest first, with their revisions in the library."""
    total = library.revision()
    listing = library.git.run("rev-list", "HEAD").split()
    numbers = {commit: total - index for index, commit in enumerate(listing)}
    out = library.git.run("log", "--format=%H%x00%cI%x00%s", "-n", str(limit), "--", path)
    commits = []
    for line in out.split("\n"):
        if not line:
            continue
        commit, when, subject = line.split("\x00", 2)
        if commit not in numbers:
            continue
        operation, separated, summary = subject.partition(": ")
        if not separated:
            operation, summary = subject, ""
        commits.append(
            {
                "revision": numbers[commit],
                "commit": commit,
                "committed_at": when,
                "operation": operation,
                "summary": summary,
            }
        )
    return {"exists": (library.path / path).is_file(), "revisions": total, "commits": commits}


def history_content(library: DiskLibrary, path: str, token: str):
    """The file ``path`` at the revision or commit ``token``, as text, or the bytes of an original.

    A token of only decimal digits is a revision number when the library has one numbered so;
    otherwise it is tried as a commit id, so a short commit id made of decimal digits still reads
    its commit instead of being refused as a revision out of range."""
    total = library.revision()
    listing = library.git.run("rev-list", "HEAD").split()
    numeric = re.fullmatch(r"[0-9]+", token)
    commit = revision = None
    if numeric:
        number = int(token)
        if 1 <= number <= total:
            commit, revision = listing[total - number], number
    if commit is None:
        if not HEX_COMMIT.fullmatch(token):
            if numeric:
                raise Problem("revision-not-found", detail=f"revision {token} for {path}")
            raise invalid()
        found = library.git.command(["rev-parse", "--verify", f"{token}^{{commit}}"], check=False)
        if found.returncode != 0:
            raise Problem("revision-not-found", detail=f"revision {token} for {path}")
        commit = found.stdout.decode().strip()
        revision = total - listing.index(commit) if commit in listing else None
    shown = library.git.command(["show", f"{commit}:{path}"], check=False)
    if shown.returncode != 0:
        raise Problem("path-not-found", detail=f"{path} in revision {token}")
    data = shown.stdout
    if path.startswith("lore/originals/"):
        if path.endswith(".pdf"):
            media = "application/pdf"
        elif path.endswith(".html"):
            media = "text/html"
        else:
            media = "application/octet-stream"
        return PlainTextResponse(data, media_type=media)
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Problem("invalid-input", detail="the file is binary") from None
    when = library.git.run("show", "-s", "--format=%cI", commit).strip()
    return {
        "library_id": None,  # filled by the route, which knows the library id
        "path": path,
        "revision": revision,
        "commit": commit,
        "committed_at": when,
        "content": content,
    }


@versions_router.get(HISTORY, operation_id="listHistory")
def list_history(
    request: Request,
    library_id: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    path = _path(request.query_params.get("path"))
    limit = integer(request, "limit", 100, 1, 500)
    page = history_listing(library, path, limit)
    return {"library_id": library_id, "path": path, **page}


@versions_router.get(HISTORY_REVISION, operation_id="readHistoryRevision")
def read_history_revision(
    request: Request,
    library_id: str,
    revision: str,
    library: DiskLibrary = Depends(opened_library),  # noqa: B008 - as the design writes it
):
    path = _path(request.query_params.get("path"))
    answer = history_content(library, path, revision)
    if isinstance(answer, dict):
        answer["library_id"] = library_id
    return answer
