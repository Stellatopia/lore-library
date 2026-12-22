"""The versions of a source (LL-L8a-1 #147): expire, reinstate, change validity, and read history.

Each of the three changes is one commit of the library (``expire``, ``reinstate``, ``validity``):
it changes the front matter of the raw file only, never its body, so the line numbers do not move
and existing citations still verify. Articles that cite the source get ``lore_needs_recompile:
"true"`` in their front matter; nothing is compiled here. The two history routes read commits and
the file at one commit through ``LibraryGit`` without changing Git.
"""

import json
import re
from contextlib import contextmanager
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from lore_library import frontmatter
from lore_library.clock import today
from lore_library.files_api import integer, invalid, opened_library, said
from lore_library.files_relations import RELATIONS_FILE
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import ARTICLE_CATEGORIES, WIKI, DiskLibrary
from lore_library.library_git import LibraryError
from lore_library.problems import Problem
from lore_library.runtime_locks import try_acquire

ITEM = "/v1/libraries/{library_id}"
SOURCE_ITEM = ITEM + "/sources/{source_id}"
EXPIRE = SOURCE_ITEM + "/expire"
REINSTATE = SOURCE_ITEM + "/reinstate"
HISTORY = ITEM + "/history"
HISTORY_REVISION = HISTORY + "/{revision}"

DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
SOURCE_ID = re.compile(r"[0-9a-f]{64}")
HEX_COMMIT = re.compile(r"[0-9a-fA-F]{4,40}")
BUSY_DETAIL = "一个编译或提问正在进行，等它结束再试"
CURRENT_PAST_DETAIL = "现行的来源不能已经过了有效期，要它过期用 `expire`"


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


def _with_relations(request, library, changes):
    hooks = request.app.state.hooks
    relations = hooks.relations_bytes(library, changes) if hooks is not None else None
    if relations is not None:
        changes[RELATIONS_FILE] = relations
    return changes


def _answer(library, library_id, source_id, affected, warnings) -> dict:
    return {
        "library_id": library_id,
        "revision": library.revision(),
        "source": said(library, library_id, library.record(source_id)),
        "affected_articles": sorted(affected),
        "deleted_articles": [],
        "changed_sources": [],
        "warnings": warnings,
    }


# -- the routes: expire, reinstate, PATCH --------------------------------------------------------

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
    record = library.record(source_id)  # 404 / 422 before the lock is taken
    with _model_lock():
        library.sync()
        record = library.record(source_id)
        path, fields = record["path"], record["frontmatter"]
        status = record["status"]
        if status != "current":
            raise Problem("invalid-source-state", detail=status)
        target = None
        if replaced_by is not None:
            if replaced_by == source_id:
                raise invalid()
            target = library.record(replaced_by)
            if target["status"] != "current":
                raise Problem("invalid-source-state", detail=target["status"])
        valid_from = fields.get("lore_valid_from")
        if valid_until is not None and isinstance(valid_from, str) and valid_until < valid_from:
            raise invalid()
        text = _text_of(library, path)
        updates = {"lore_status": "superseded" if replaced_by else "expired"}
        if replaced_by:
            updates["lore_superseded_by"] = replaced_by
        if valid_until is not None:
            updates["lore_valid_until"] = valid_until
        if reason is not None:
            updates["lore_reason"] = reason
        changes = {path: frontmatter.replace(text, updates).encode("utf-8")}
        if target is not None:
            target_text = _text_of(library, target["path"])
            supersedes = _supersedes_of(target["frontmatter"])
            if source_id not in supersedes:
                supersedes.append(source_id)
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
        library.apply(_with_relations(request, library, changes), "expire", summary)
        return _answer(library, library_id, source_id, affected, warnings)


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
    library.record(source_id)  # 404 / 422 before the lock is taken
    with _model_lock():
        library.sync()
        record = library.record(source_id)
        path, fields = record["path"], record["frontmatter"]
        status = record["status"]
        if status == "current":
            raise Problem("invalid-source-state", detail=status)
        text = _text_of(library, path)
        updates = {"lore_status": "current", "lore_superseded_by": None, "lore_reason": None}
        valid_until = fields.get("lore_valid_until")
        if isinstance(valid_until, str) and valid_until < today().isoformat():
            updates["lore_valid_until"] = None
        changes = {path: frontmatter.replace(text, updates).encode("utf-8")}
        warnings = []
        superseded_by = fields.get("lore_superseded_by")
        if status == "superseded" and isinstance(superseded_by, str):
            try:
                target = library.record(superseded_by)
            except LibraryError as error:
                if error.reason != "source-not-found":
                    raise
                warnings.append(f"{superseded_by}: the source that superseded it is gone; skipped")
            else:
                supersedes = _supersedes_of(target["frontmatter"])
                if source_id in supersedes:
                    supersedes = [item for item in supersedes if item != source_id]
                    target_text = _text_of(library, target["path"])
                    changes[target["path"]] = frontmatter.replace(
                        target_text, {"lore_supersedes": supersedes}
                    ).encode("utf-8")
        marked, affected, article_warnings = _mark_articles(library, path)
        changes.update(marked)
        warnings += article_warnings
        library.apply(_with_relations(request, library, changes), "reinstate", f"{path} reinstated")
        return _answer(library, library_id, source_id, affected, warnings)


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
    record = library.record(source_id)  # 404 / 422 before the lock is taken
    with _model_lock():
        library.sync()
        record = library.record(source_id)
        path, fields = record["path"], record["frontmatter"]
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
            return _answer(library, library_id, source_id, [], warnings)
        text = _text_of(library, path)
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
        library.apply(_with_relations(request, library, changes), "validity", summary)
        return _answer(library, library_id, source_id, affected, warnings)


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
    """The file ``path`` at the revision or commit ``token``, as text, or the bytes of an original."""
    total = library.revision()
    listing = library.git.run("rev-list", "HEAD").split()
    if re.fullmatch(r"[0-9]+", token):
        number = int(token)
        if number < 1 or number > total:
            raise Problem("revision-not-found", detail=f"revision {token} for {path}")
        commit, revision = listing[total - number], number
    elif HEX_COMMIT.fullmatch(token):
        found = library.git.command(["rev-parse", "--verify", f"{token}^{{commit}}"], check=False)
        if found.returncode != 0:
            raise Problem("revision-not-found", detail=f"revision {token} for {path}")
        commit = found.stdout.decode().strip()
        revision = total - listing.index(commit) if commit in listing else None
    else:
        raise invalid()
    shown = library.git.command(["show", f"{commit}:{path}"], check=False)
    if shown.returncode != 0:
        raise Problem("path-not-found", detail=f"{path} in revision {token}")
    data = shown.stdout
    if path.startswith("lore/originals/"):
        media = "application/pdf" if path.endswith(".pdf") else "application/octet-stream"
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
