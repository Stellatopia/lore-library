"""The read-only pages of the ``files`` storage (LL-L10a-1).

Every route of this module is outside the OpenAPI document (``include_in_schema=False``) and only
answers a request whose ``Host`` is a loopback address. A problem of the service is answered as a
page that holds its status code, its kind and the detail, never as a blank page or a 500. The
pages read the content of the last commit: what is uncommitted in the work tree is counted, not
shown. Nothing here writes a library file.
"""

import json
import posixpath
import re
import time
from collections import Counter
from contextlib import aclosing
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import cast
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.routing import APIRoute
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.background import BackgroundTask, BackgroundTasks
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, UploadFile

from lore_library import frontmatter
from lore_library.citations import CitationError, parse_article, split_lines, verify_article
from lore_library.files_api import (
    CHANGES,
    adopt_library,
    archive_library_at,
    create_library,
    create_source,
    direct_upload,
    mistyped_sentence,
    network_service,
    original_bytes,
    problem_for,
    restore_library_at,
    update_library_at,
    upload_byte_limit,
)
from lore_library.files_ask import ask_libraries_route, ask_route
from lore_library.files_compile import (
    CompileScope,
    compile_library,
    compile_runtime,
    needs_recompile,
    survey,
)
from lore_library.files_index import status_of
from lore_library.files_relations import list_relations
from lore_library.files_search import _search_values, search_route
from lore_library.files_versions import (
    _date,
    _mark_articles,
    _reason,
    _source_id,
    expire_source_with,
    history_content,
    history_listing,
    reinstate_source_with,
    remove_source_with,
    update_source_validity_with,
)
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import ARTICLE_CATEGORIES, RAW_TYPES, valid_name
from lore_library.library_git import LibraryError
from lore_library.network import graph as network_graph
from lore_library.network.lightrag import LightRAGError
from lore_library.network.page_runtime import NETWORK_DATABASE_VARIABLE, network_runtime
from lore_library.network.query import NetworkQueryService
from lore_library.network.service import NetworkError
from lore_library.page import home_scope, render, views
from lore_library.problems import Problem
from lore_library.source_view import SourceFileError, make_raw_source

CSP = "default-src 'self'"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"page.css": "text/css", "app.js": "text/javascript"}
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
UPLOAD_CHUNK = 64 * 1024
SPOOL_MAX = 1024 * 1024  # bytes of a staged upload kept in memory before a temporary file
FIELD_MOST = 1024 * 1024  # bytes one text field of an upload form may hold


def loopback_host(host):
    """Whether ``Host`` names the local machine: ``127.0.0.1``, ``localhost`` or ``[::1]``, with
    or without a port."""
    if not host:
        return False
    host = host.strip()
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return False
        name, rest = host[: end + 1].lower(), host[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
    else:
        if ":" in host:
            name, _, port = host.partition(":")
            if not port.isdigit():
                return False
        else:
            name = host
        name = name.lower()
    return name in LOOPBACK_HOSTS


def secure(response):
    response.headers["Content-Security-Policy"] = CSP
    return response


def html(content, status=200):
    return secure(HTMLResponse(content, status_code=status))


def problem_response(error):
    detail = error.detail
    return html(views.error_page(error.status, error.kind, detail), error.status)


NETWORK_STATUS = {
    "invalid-input": 422,
    "network-not-found": 404,
    "mapping-not-found": 404,
    "library-not-selected": 409,
    "default-upload-library": 409,
    "library-referenced": 409,
    "version-changed": 409,
    "source-changed": 409,
    "source-moved": 409,
    "source-not-current": 409,
    "library-unavailable": 503,
    "index-paused": 409,
    "index-untrusted": 502,
    "network-not-deleted": 409,
    "cleanup-item-not-found": 404,
}


def network_problem_response(error):
    status = NETWORK_STATUS.get(error.reason, 409)
    return html(views.error_page(status, error.reason, str(error)), status)


def same_origin(request):
    """Whether a page POST comes from this service itself: ``Sec-Fetch-Site`` is ``same-origin`` or
    ``none`` when the browser sends it, else the ``Origin`` names the ``Host`` of the request."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site.strip().lower() in ("same-origin", "none")
    origin = request.headers.get("origin")
    if not origin:
        return False
    parts = urlsplit(origin.strip())
    host = request.headers.get("host", "").strip().lower()
    return parts.scheme in ("http", "https") and parts.netloc.lower() == host


async def form_text(request):
    """The text fields of a page form."""
    form = await request.form()
    return {name: value for name, value in form.items() if isinstance(value, str)}


class UploadForm:
    """The form of one page upload, taken from the multipart stream itself: every file part is
    staged at most ``limit + 1`` bytes for its own filename, and once one reaches that the rest
    of the request body is not pulled, so a large upload is refused before it is all received.
    The staged files are closed with ``close``."""

    def __init__(self, max_upload_bytes, charset="utf-8"):
        self.max_upload_bytes = max_upload_bytes
        self.charset = charset
        self.fields = {}
        self.uploads = {}
        self.all_uploads = []
        self.pending = []
        self.over_limit = False
        self._headers = []
        self._header_name = bytearray()
        self._header_value = bytearray()
        self._field_name = ""
        self._field = bytearray()
        self._upload = None
        self._limit = 0
        self._size = 0

    def _decode(self, value):
        try:
            return value.decode(self.charset)
        except (UnicodeDecodeError, LookupError):
            return value.decode("latin-1")

    def on_part_begin(self):
        self._headers = []
        self._header_name.clear()
        self._header_value.clear()
        self._field_name = ""
        self._field = bytearray()
        self._upload = None
        self._limit = 0
        self._size = 0

    def on_header_field(self, data, start, end):
        self._header_name += data[start:end]

    def on_header_value(self, data, start, end):
        self._header_value += data[start:end]

    def on_header_end(self):
        self._headers.append((bytes(self._header_name), bytes(self._header_value)))
        self._header_name.clear()
        self._header_value.clear()

    def on_headers_finished(self):
        values = {name.lower(): value for name, value in self._headers}
        _, options = parse_options_header(values.get(b"content-disposition", b""))
        self._field_name = self._decode(options.get(b"name", b""))
        if b"filename" not in options:
            return
        filename = self._decode(options[b"filename"])
        self._limit = upload_byte_limit(filename, self.max_upload_bytes)
        self._upload = UploadFile(
            file=SpooledTemporaryFile(max_size=SPOOL_MAX),
            size=0,
            filename=filename,
            headers=Headers(raw=self._headers),
        )
        self.uploads[self._field_name] = self._upload
        self.all_uploads.append(self._upload)

    def on_part_data(self, data, start, end):
        if self.over_limit:
            return
        piece = data[start:end]
        if self._upload is not None:
            room = self._limit + 1 - self._size
            take = piece[:room]
            if take:
                self.pending.append((self._upload, take))
                self._size += len(take)
            if len(piece) >= room:
                self.over_limit = True
            return
        if len(self._field) + len(piece) > FIELD_MOST:
            raise Problem("invalid-input", detail="表单字段太长")
        self._field += piece

    def on_part_end(self):
        if self._upload is None:
            self.fields[self._field_name] = self._decode(bytes(self._field))

    def on_end(self):
        pass

    async def flush(self):
        pending, self.pending = self.pending, []
        for upload, piece in pending:
            await upload.write(piece)

    async def ready(self):
        for upload in self.all_uploads:
            await upload.seek(0)

    async def close(self):
        for upload in self.all_uploads:
            await upload.close()


def parser_callbacks(form):
    return {
        "on_part_begin": form.on_part_begin,
        "on_part_data": form.on_part_data,
        "on_part_end": form.on_part_end,
        "on_header_field": form.on_header_field,
        "on_header_value": form.on_header_value,
        "on_header_end": form.on_header_end,
        "on_headers_finished": form.on_headers_finished,
        "on_end": form.on_end,
    }


async def streamed_form(request: Request, max_upload_bytes):
    """The form of one page upload, read from the request stream in multipart callbacks: the
    body is pulled chunk by chunk and the loop stops as soon as a file part has ``limit + 1``
    bytes. The caller closes the result."""
    media, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary")
    if media != b"multipart/form-data" or not boundary:
        raise Problem("invalid-input")
    charset = params.get(b"charset", b"utf-8")
    if isinstance(charset, bytes):
        charset = charset.decode("latin-1")
    form = UploadForm(max_upload_bytes, charset)
    parser = MultipartParser(boundary, parser_callbacks(form))
    try:
        async with aclosing(request.stream()) as stream:
            try:
                async for chunk in stream:
                    parser.write(chunk)
                    await form.flush()
                    if form.over_limit:
                        break
                else:
                    parser.finalize()
                    await form.flush()
            except FormParserError:
                raise Problem("invalid-input") from None
        await form.ready()
    except BaseException:
        await form.close()
        raise
    return form


async def read_upload(upload, limit):
    """The bytes of ``upload``, at most ``limit`` of them, read in chunks: one byte past the limit
    is refused with 413 and the rest of the upload is left unread, not held in memory."""
    chunks, size = [], 0
    while chunk := await upload.read(min(UPLOAD_CHUNK, limit + 1 - size)):
        size += len(chunk)
        if size > limit:
            raise Problem("source-too-large")
        chunks.append(chunk)
    return b"".join(chunks)


class PageRoute(APIRoute):
    """The route of a page: the loopback host, the security header and the errors as pages."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request: Request):
            if not loopback_host(request.headers.get("host", "")):
                return html(
                    views.error_page(403, "host-not-allowed", "Host must be a loopback address"),
                    403,
                )
            if request.method == "POST" and not same_origin(request):
                return html(
                    views.error_page(
                        403, "cross-origin-request", "Page forms accept same-origin requests only"
                    ),
                    403,
                )
            try:
                response = await original(request)
            except Problem as error:
                response = problem_response(error)
            except LibraryError as error:
                response = problem_response(problem_for(error))
            except NetworkError as error:
                response = network_problem_response(error)
            except LightRAGError as error:
                response = html(views.error_page(502, "lightrag-unavailable", str(error)), 502)
            return secure(response)

        return handle


pages = APIRouter(route_class=PageRoute, include_in_schema=False)


class Snapshot:
    """The files of the library as the last commit holds them, and nothing of the work tree."""

    def __init__(self, library):
        self.library = library
        self.head = library.git.head()
        listing = library.git.command(("ls-tree", "-r", "-z", "--name-only", self.head)).stdout.decode(
            "utf-8"
        )
        self.paths = sorted(
            path for path in listing.split("\0") if path and path != ".lore" and not path.startswith(".lore/")
        )

    def data(self, path):
        return self.library.git.content(self.head, path)

    def text(self, path):
        return self.data(path).decode("utf-8")


def raw_source_paths(paths):
    return [
        path
        for path in paths
        if path.startswith("raw/") and path.endswith(".md") and path.rsplit("/", 1)[-1] != "_index.md"
    ]


def article_paths(paths):
    found = []
    for path in paths:
        parts = path.split("/")
        if (
            len(parts) == 3
            and parts[0] == "wiki"
            and parts[1] in ARTICLE_CATEGORIES
            and parts[2].endswith(".md")
            and parts[2] != "_index.md"
        ):
            found.append(path)
    return found


def fields_of(snapshot, path):
    try:
        head, _ = frontmatter.split(snapshot.text(path))
        return frontmatter.load(head)
    except (LibraryError, UnicodeDecodeError, FrontmatterError):
        return None


def marks_of(snapshot):
    """The marks of the tree: expired and superseded sources, articles to rewrite."""
    marks = {}
    for path in raw_source_paths(snapshot.paths):
        fields = fields_of(snapshot, path)
        if fields is None:
            continue
        status = fields.get("lore_status", "current")
        if status == "expired":
            marks.setdefault(path, []).append(("过期", "expired"))
        elif status == "superseded":
            marks.setdefault(path, []).append(("被取代", "superseded"))
    for path in snapshot.paths:
        if path.startswith("wiki/") and path.endswith(".md"):
            fields = fields_of(snapshot, path)
            if fields is not None and needs_recompile(fields):
                marks.setdefault(path, []).append(("待重写", "needs-recompile"))
    return marks


def uncommitted_count(library):
    listing = library.git.run("status", "--porcelain", "-z", "--no-renames", "-uall")
    return len([entry for entry in listing.split("\0") if entry])


def last_compile_time(library):
    for entry in library.history():
        if entry["operation"] == "compile":
            return entry["time"]
    return None


def checked_path(path):
    """A library-relative path of one file, or 422 when it is absent or not one."""
    if not isinstance(path, str) or not path or "\0" in path or "\\" in path or path.startswith("/"):
        raise Problem("invalid-input")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise Problem("invalid-input")
    return path


def safe_back(back):
    """The address ``返回`` may point to: a path of this service, never another site."""
    if isinstance(back, str) and back.startswith("/") and not back.startswith("//"):
        if "\r" not in back and "\n" not in back:
            return back
    return None


def line_range(start, end, count):
    """``(first, last)`` of a body range, None when neither is given, 422 when it is not valid."""
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise Problem("invalid-input")
    if not (start.isdigit() and end.isdigit()):
        raise Problem("invalid-input")
    first, last = int(start), int(end)
    if first < 1 or last < first or last > count:
        raise Problem("invalid-input")
    return first, last


def raw_source_of(snapshot, path):
    """The raw file of the last commit as ``citations`` reads it, or ``invalid-source-file``."""
    try:
        data = snapshot.data(path)
        text = data.decode("utf-8")
        head, _ = frontmatter.split(text)
        frontmatter.load(head)
        return make_raw_source(path, data)
    except UnicodeDecodeError:
        raise Problem("invalid-source-file", path) from None
    except FrontmatterError as error:
        raise Problem("invalid-source-file", f"{path}: {error}") from None
    except SourceFileError as error:
        raise Problem("invalid-source-file", str(error)) from None


@pages.get("/")
def root(request: Request):
    query = urlencode(list(request.query_params.multi_items()))
    return RedirectResponse("/page/libraries" + (f"?{query}" if query else ""), status_code=307)


def libraries_page_data(hub, open_libraries):
    """The active and archived libraries the list shows, read in one block off the event loop."""
    records, warnings = hub.libraries("active")
    items = []
    for record in records:
        library = open_libraries.get(record["id"])
        snapshot = Snapshot(library)
        items.append(
            {
                "id": record["id"],
                "name": record["name"],
                "title": record.get("title") or record["name"],
                "description": record.get("description") or "",
                "source_count": len(raw_source_paths(snapshot.paths)),
                "article_count": len(article_paths(snapshot.paths)),
            }
        )
    archived_records, archived_warnings = hub.libraries("archived")
    archived = []
    for record in archived_records:
        # The revision is counted on the repository of the archived library (LL-204): the page
        # takes it from here, it does not open the directory itself.
        archived.append(
            {
                "id": record["id"],
                "name": record["name"],
                "title": record.get("title") or record["name"],
                "description": record.get("description") or "",
                "revision": hub.archived_revision(record["name"]),
            }
        )
    return items, warnings, archived, archived_warnings


def home_scope_records(hub, runtime):
    """The active libraries and the knowledge networks the home dialog can select."""
    try:
        records, _warnings = hub.libraries("active")
    except LibraryError:
        records = []
    libraries = [
        {"id": record["id"], "name": record["name"], "title": record.get("title") or record["name"]}
        for record in records
    ]
    networks = []
    if runtime is not None:
        try:
            networks = [
                {"id": network["id"], "name": network["name"]} for network in runtime.service.list_networks()
            ]
        except (NetworkError, psycopg.Error):
            networks = []
    return libraries, networks


async def render_home(request: Request, *, message=None, exchange=None, chooser=None, **extra):
    state = request.app.state
    items, warnings, archived, archived_warnings = await run_in_threadpool(
        libraries_page_data, state.hub, state.libraries
    )
    return html(
        views.libraries_page(
            items,
            warnings,
            archived=archived,
            archived_warnings=archived_warnings,
            message=message,
            exchange=exchange,
            chooser=chooser,
            **extra,
        )
    )


@pages.get("/page/libraries")
async def libraries(request: Request):
    network = None
    network_id = request.query_params.get("network")
    if network_id:
        runtime = await run_in_threadpool(network_runtime, request)
        if runtime is not None:
            try:
                network = await run_in_threadpool(runtime.service.get_network, network_id)
            except (NetworkError, psycopg.Error):
                network = None
    return await render_home(
        request,
        preselected_network=network,
        pending_query=request.query_params.get("query") or "",
    )


def _home_question(raw):
    question = (raw or "").strip()
    if not 1 <= len(question) <= 2000 or "\0" in question:
        raise Problem("invalid-input", detail="问题需要 1 到 2000 个字符")
    try:
        question.encode("utf-8")
    except UnicodeError:
        raise Problem("invalid-input", detail="问题不是有效的文字") from None
    return question


def _scope_refusal(error):
    return html(views.error_page(422, error.kind, error.detail), 422)


def _scope_violation(body, allowed):
    """Why the answer is outside the selected scope, or ``None`` when every entry is inside it.

    Fails closed: a missing or malformed body, entry or ``library_id`` is a violation too.
    """
    if not isinstance(body, dict):
        return "回答格式不对"
    for key in ("references", "articles", "evidence"):
        entries = body.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list):
            return f"{key} 格式不对"
        for entry in entries:
            if not isinstance(entry, dict):
                return f"{key} 条目格式不对"
            library_id = entry.get("library_id")
            if not isinstance(library_id, str) or library_id not in allowed:
                return f"{key} 条目缺少所选范围的库编号" if not isinstance(library_id, str) else library_id
    return None


@pages.post("/page/ask")
async def home_ask_page(request: Request):
    """The home dialog (issue #360): resolve @library, #network or a natural-language name, ask
    that scope and render the exchange. An unclear scope only offers choices; nothing is searched
    until the scope is one or two libraries or one network."""
    form = await form_text(request)
    state = request.app.state
    runtime = await run_in_threadpool(network_runtime, request)
    libraries, networks = await run_in_threadpool(home_scope_records, state.hub, runtime)
    if "scope" in form:
        question = _home_question(form.get("question") or "")
        try:
            selected = home_scope.resolve_choice(form.get("scope") or "", libraries, networks)
        except home_scope.ScopeError as error:
            return _scope_refusal(error)
        message = ""
    else:
        message = form.get("message") or ""
        if not message.strip():
            raise Problem("invalid-input", detail="请输入问题")
        try:
            outcome = home_scope.parse_message(message, libraries, networks)
        except home_scope.ScopeError as error:
            return _scope_refusal(error)
        question = _home_question(outcome.question)
        if outcome.selected is None:
            chooser = {
                "message": outcome.message,
                "candidates": outcome.candidates,
                "question": question,
            }
            return await render_home(request, message=message, chooser=chooser)
        selected = outcome.selected
    if selected.kind == "libraries":
        if not 1 <= len(selected.ids) <= 2 or len(set(selected.ids)) != len(selected.ids):
            return _scope_refusal(
                home_scope.ScopeError("scope-too-many-libraries", "一次只能查一个或两个不同的个人库。")
            )
        values = {"question": question, "library_ids": list(selected.ids)}
        body = await ask_libraries_route(request, values)
        allowed = set(selected.ids)
        titles = {item["id"]: item["title"] or item["name"] for item in libraries}
        scope_label = "个人库 " + "、".join(selected.labels)
    else:
        network_id = selected.ids[0]
        if runtime is None:
            return network_unavailable()
        if runtime.index is None:
            return html(
                views.error_page(
                    503,
                    "lightrag-unconfigured",
                    runtime.lightrag_error or "LightRAG 未配置",
                ),
                503,
            )
        selected_records = await run_in_threadpool(runtime.service.list_libraries, network_id)
        allowed = {item["library_id"] for item in selected_records}
        query = NetworkQueryService(
            runtime.service.conninfo,
            state.libraries,
            runtime.index.lightrag,
            model=state.model,
        )
        body = await run_in_threadpool(query.ask, network_id, question)
        titles = await run_in_threadpool(library_labels, state.hub, allowed)
        scope_label = "知识网 " + selected.labels[0]
    leaked = _scope_violation(body, allowed)
    if leaked is not None:
        return html(
            views.error_page(502, "cross-scope-result", f"回答包含所选范围之外的库：{leaked}"),
            502,
        )
    exchange = {"scope_label": scope_label, "question": question, "body": body, "titles": titles}
    return await render_home(request, message="", exchange=exchange)


@pages.get("/page/libraries/adopt")
def adopt_list_page(request: Request):
    """The directories below ``topics/`` that no registered library holds: the ones a page can
    adopt. ``.archive`` and every dotted name are not libraries to adopt."""
    hub = request.app.state.hub
    try:
        registered = set(hub.registry()["wikis"])
    except LibraryError as error:
        # A root that holds ``topics/`` alone has no registry yet (``_registry_maybe`` says so of
        # it): every directory below ``topics/`` is one to adopt. A registry that is there and
        # cannot be read had the service refuse to start, so it is not what this is.
        if error.reason != "hub-misconfigured":
            raise
        registered = set()
    topics = hub.path / "topics"
    names = []
    if topics.is_dir():
        for path in sorted(topics.iterdir()):
            if path.is_dir() and not path.name.startswith(".") and path.name not in registered:
                names.append(path.name)
    return html(views.adopt_list_page(names))


@pages.get("/page/libraries/adopt/confirm")
def adopt_confirm_page(name: str | None = None):
    if not valid_name(name):
        raise Problem("invalid-input")
    return html(views.adopt_confirm_page(name))


@pages.post("/page/libraries/adopt")
async def adopt_submit_page(request: Request):
    form = await form_text(request)
    name = form.get("name")
    if not valid_name(name) or form.get("confirm") != "yes":  # only the confirm page leads here
        raise Problem("invalid-input")
    response = await run_in_threadpool(adopt_library, request, {"name": name})
    record = json.loads(response.body)
    return RedirectResponse(f"/page/libraries/{record['id']}", status_code=303)


def library_page_data(hub, open_libraries, library_id):
    """The library and its tree for the page, read in one block off the event loop."""
    library = open_libraries.get(library_id)
    snapshot = Snapshot(library)
    config = fields_of(snapshot, "config.md") or {}
    name = library.path.name
    title = str(config.get("title") or name)
    # the description of the registry, as record_held reads it
    _, entry = hub.entry(library_id)
    paths = snapshot.paths
    articles = article_paths(paths)
    needs = sum(1 for path in articles if (fields := fields_of(snapshot, path)) and needs_recompile(fields))
    overview = {
        "sources": len(raw_source_paths(paths)),
        "articles": len(articles),
        "needs_recompile": needs,
        "last_compile": last_compile_time(library),
    }
    return {
        "library": library,
        "title": title,
        "name": name,
        "overview": overview,
        "tree": views.sidebar_html(library_id, paths, marks_of(snapshot)),
        "description": str(entry.get("description") or ""),
        "uncommitted": uncommitted_count(library),
        "revision": library.revision(),
    }


@pages.get("/page/libraries/{library_id}")
async def library_page(request: Request, library_id: str):
    state = request.app.state
    data = await run_in_threadpool(library_page_data, state.hub, state.libraries, library_id)
    index_status = await run_in_threadpool(status_of, state.qmd, state.qmd_home, data["library"], False)
    return html(
        views.library_page(
            data["title"],
            data["name"],
            data["overview"],
            data["tree"],
            library_id=library_id,
            uncommitted=data["uncommitted"],
            revision=data["revision"],
            description=data["description"],
            index_status=index_status,
        )
    )


def form_revision(form):
    """The revision a page form carries, as a number; 422 when the form says none."""
    raw = form.get("revision") or ""
    if not raw.isdigit():
        raise Problem("invalid-input")
    return int(raw)


@pages.post("/page/libraries/{library_id}/settings")
async def settings_page(request: Request, library_id: str):
    library = request.app.state.libraries.get(library_id)
    form = await form_text(request)
    title = form.get("title") or ""
    description = form.get("description")
    if not title and not description:
        raise Problem("invalid-input")  # the interface takes a title or a description, at least one
    values = {"title": title or None, "description": description}
    for field, longest in CHANGES.items():
        value = values.get(field)
        if value is not None and (len(value) > longest or "\0" in value):
            raise Problem("invalid-input")
    await run_in_threadpool(update_library_at, request, library_id, library, form_revision(form), values)
    return RedirectResponse(f"/page/libraries/{library_id}", status_code=303)


@pages.get("/page/libraries/{library_id}/archive")
async def archive_confirm_page(request: Request, library_id: str):
    """The page that asks whether to archive the library: it disappears from the list until it is
    restored, so this step is not done from a link alone."""
    library = request.app.state.libraries.get(library_id)
    name = library.path.name
    title = str(library.config().get("title") or name)
    revision = await run_in_threadpool(library.revision)
    return html(views.archive_confirm_page(library_id, title, name, revision))


@pages.post("/page/libraries/{library_id}/archive")
async def archive_page(request: Request, library_id: str):
    form = await form_text(request)
    reason = (form.get("reason") or "").strip()
    if len(reason) > 500 or "\0" in reason:
        raise Problem("invalid-input")
    await run_in_threadpool(
        archive_library_at, request, library_id, form_revision(form), reason=reason or None
    )
    # The page of the library is gone with the archive: back to the list.
    return RedirectResponse("/page/libraries", status_code=303)


@pages.post("/page/libraries/{library_id}/restore")
async def restore_page(request: Request, library_id: str):
    form = await form_text(request)
    await run_in_threadpool(restore_library_at, request, library_id, form_revision(form))
    return RedirectResponse(f"/page/libraries/{library_id}", status_code=303)


@pages.post("/page/libraries")
async def create_library_page(request: Request):
    form = await form_text(request)
    name = (form.get("name") or "").strip()
    if not name or "\0" in name or len(name) > 120:
        raise Problem("invalid-input")
    values = {
        "name": name,
        "title": form.get("title") or None,
        "description": form.get("description") or None,
    }
    for field, longest in CHANGES.items():
        value = values.get(field)
        if value is not None and (len(value) > longest or "\0" in value):
            raise Problem("invalid-input")
    response = await run_in_threadpool(create_library, request, values)
    record = json.loads(response.body)
    return RedirectResponse(f"/page/libraries/{record['id']}", status_code=303)


def management_rejections(service, library_id, source_ids):
    if service is None or not source_ids:
        return {}, ""
    try:
        return service.rejections_for_sources(library_id, source_ids), ""
    except psycopg.Error:
        # Original files remain available for human review during an approval-store outage.
        return {}, "暂时无法读取知识网的拒绝记录。"


@pages.get("/page/libraries/{library_id}/sources")
async def sources_page(request: Request, library_id: str):
    """The list of the sources of the library, every readable one of them, as the library itself
    lists them: no paging, no fields of the interface. A raw file whose front matter cannot be
    read, or whose ``lore_status`` is none of the three values, costs no row and is said above
    the table."""
    library = request.app.state.libraries.get(library_id)
    unreadable, mistyped = [], []

    def read_sources():
        records = library.sources(unreadable=unreadable, mistyped=mistyped)
        return records, list(unreadable), list(mistyped)

    records, unreadable, mistyped = await run_in_threadpool(read_sources)
    left_out = set(mistyped)
    items = [record for record in records if record["path"] not in left_out]
    warnings = unreadable + [mistyped_sentence(record) for record in records if record["path"] in left_out]
    decisions, warning = await run_in_threadpool(
        management_rejections, network_service(request), library_id, [record["source_id"] for record in items]
    )
    if warning:
        warnings.append(warning)
    return html(
        views.sources_page(
            library_id, items, warnings, unreadable_count=len(unreadable), rejections=decisions
        )
    )


@pages.get("/page/libraries/{library_id}/sources/{source_id}/original")
async def original_page(request: Request, library_id: str, source_id: str):
    """The original of a PDF source as it was uploaded, checked against the digest its name
    carries, as an attachment named by the digest. A text source has no original: 422."""
    library = request.app.state.libraries.get(library_id)
    record = library.record(source_id)
    if record["format"] != "pdf":
        raise Problem("invalid-input", detail="这份来源不是 PDF，没有原件可下")
    response = await run_in_threadpool(original_bytes, library, record)
    response.headers["Content-Disposition"] = f'attachment; filename="{source_id}.pdf"'
    return secure(response)


def upload_lore_fields(form):
    """The validity fields of an upload form, as given: the same fields the API takes of its
    query parameters, passed to the precheck once it knows the bytes are new."""

    def given(name):
        value = form.fields.get(name)
        return value if isinstance(value, str) and value.strip() else None

    return {
        "valid_from": given("valid_from"),
        "valid_until": given("valid_until"),
        "status": None,
        "reason": given("reason"),
    }


def upload_kind(form):
    """The optional directory field of an upload form, refused when it is not one RAW_TYPES names."""
    kind = form.fields.get("type") or None
    if kind is not None and (not isinstance(kind, str) or kind not in RAW_TYPES):
        raise Problem("invalid-input")
    return kind


@pages.post("/page/libraries/{library_id}/sources")
async def upload_page(request: Request, library_id: str):
    library = request.app.state.libraries.get(library_id)
    form = await streamed_form(request, request.app.state.settings.max_upload_bytes)
    try:
        upload = form.uploads.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise Problem("invalid-input")
        limit = upload_byte_limit(upload.filename, request.app.state.settings.max_upload_bytes)
        data = await read_upload(upload, limit)
        if form.over_limit:
            raise Problem("source-too-large")
        kind = upload_kind(form)
        given_fields = upload_lore_fields(form)
        response = await run_in_threadpool(
            create_source, request, library_id, (upload.filename, kind, data, given_fields), library
        )
    finally:
        await form.close()
    record = json.loads(response.body)
    return RedirectResponse(views.view_url(library_id, record["path"]), status_code=303)


def _latest_compile_report(runtime_dir, library):
    """The newest compile record of ``library`` below ``runtime_dir``, or None."""
    try:
        wiki_id = str(library.config().get("wiki_id"))
    except LibraryError:
        return None
    directory = Path(runtime_dir) / "runs"
    try:
        candidates = list(directory.glob("compile-*.json"))
    except OSError:
        return None
    newest = None
    for path in candidates:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("kind") != "compile":
            continue
        if str(record.get("library_id")) != wiki_id:
            continue
        try:
            stamp = (str(record.get("ended_at") or ""), path.stat().st_mtime_ns)
        except OSError:
            continue
        if newest is None or stamp > newest[0]:
            newest = (stamp, record)
    return newest[1] if newest else None


def _note_reason(reasons, key, text):
    if isinstance(key, str) and key and isinstance(text, str) and text:
        reasons.setdefault(key, text)


def _compile_reasons(report):
    """The failure reason the compile report records for each item, by source path or article
    slug. An item the report has no entry for has no key here."""
    reasons = {}
    if not isinstance(report, dict):
        return reasons
    for item in report.get("not_accepted") or []:
        if not isinstance(item, dict):
            continue
        errors = [error for error in item.get("errors") or [] if isinstance(error, dict)]
        text = "；".join(views.error_text(error) for error in errors)
        _note_reason(reasons, item.get("slug"), text)
        _note_reason(reasons, item.get("path"), text)
    for item in report.get("skipped") or []:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        code = item.get("code") or ""
        text = f"{code}（{path}）" if path else code
        _note_reason(reasons, item.get("slug"), text)
        _note_reason(reasons, path, text)
    for item in report.get("not_covered") or []:
        if not isinstance(item, dict):
            continue
        _note_reason(reasons, item.get("path"), item.get("reason"))
    for error in report.get("errors") or []:
        if not isinstance(error, dict):
            continue
        code = error.get("code")
        detail = error.get("detail")
        if not isinstance(code, str) or not isinstance(detail, str):
            continue
        text = views.error_text(error)
        if code in (
            "flagged-article-missing",
            "slug-not-found",
            "invalid-slug",
            "duplicate-slug",
            "slug-exists",
        ):
            _note_reason(reasons, detail, text)
        elif code in ("uncovered-source-missing", "source-not-found", "source-outside-raw"):
            _note_reason(reasons, detail, text)
        elif code == "input-too-large":
            slug, separated, _ = detail.partition(": ")
            if separated:
                _note_reason(reasons, slug, text)
    return reasons


@pages.get("/page/libraries/{library_id}/backlog")
async def backlog_page(request: Request, library_id: str):
    """The three lists of the backlog: uncovered sources, flagged articles, stale articles, each
    with the failure reason of the newest compile report of this library."""
    library = request.app.state.libraries.get(library_id)

    def read():
        report = _latest_compile_report(request.app.state.runtime_dir, library)
        return survey(library), _compile_reasons(report)

    survey_results, reasons = await run_in_threadpool(read)
    return html(views.backlog_page(library_id, survey_results, reasons))


@pages.get("/page/libraries/{library_id}/relations")
async def relations_page(request: Request, library_id: str):
    """The lines of ``lore/relations.jsonl``, grouped into one table per kind."""
    library = request.app.state.libraries.get(library_id)
    body = await list_relations(request, library_id, library)
    return html(views.relations_page(library_id, body.get("relations") or []))


@pages.get("/page/libraries/{library_id}/index")
async def index_page(request: Request, library_id: str):
    """The status of the search index, read only: nothing is updated."""
    library = request.app.state.libraries.get(library_id)
    status = await run_in_threadpool(
        status_of, request.app.state.qmd, request.app.state.qmd_home, library, False
    )
    return html(views.index_page(library_id, status))


@pages.post("/page/libraries/{library_id}/index")
async def rebuild_index_page(request: Request, library_id: str):
    """The rebuild of the search index: every collection brought current, and how long it took."""
    library = request.app.state.libraries.get(library_id)
    began = time.monotonic()
    status = await run_in_threadpool(
        status_of, request.app.state.qmd, request.app.state.qmd_home, library, True
    )
    duration_s = round(time.monotonic() - began, 3)
    return html(views.index_result_page(library_id, status, duration_s))


@pages.post("/page/libraries/{library_id}/compile")
async def compile_page(request: Request, library_id: str):
    library = request.app.state.libraries.get(library_id)
    form = await form_text(request)
    scope = form.get("scope", "incremental")
    if scope not in ("incremental", "all"):
        raise Problem("invalid-input")
    report = await run_in_threadpool(
        compile_library,
        library,
        cast(CompileScope, scope),
        compile_runtime(request.app),
    )
    return html(views.compile_result_page(library_id, report))


@pages.post("/page/libraries/{library_id}/ask")
async def ask_page(request: Request, library_id: str):
    library = request.app.state.libraries.get(library_id)
    form = await form_text(request)
    question = (form.get("question") or "").strip()
    if not 1 <= len(question) <= 2000 or "\0" in question:
        raise Problem("invalid-input")
    body = await ask_route(request, library_id, {"question": question})
    title = str(library.config().get("title") or library.path.name)
    return html(views.ask_result_page(library_id, title, body))


@pages.get("/page/libraries/{library_id}/search")
def search_form_page(request: Request, library_id: str):
    """The page that holds only the search form of one library (LL-208)."""
    request.app.state.libraries.get(library_id)  # 404 as the error page when it is unknown
    return html(views.search_page(library_id))


@pages.post("/page/libraries/{library_id}/search")
async def search_page(request: Request, library_id: str):
    """The search of one library: the form values checked here, the JSON route of the same
    interface does the search and writes the record (LL-208)."""
    library = request.app.state.libraries.get(library_id)
    form = await form_text(request)
    raw_top_k = (form.get("top_k") or "").strip()
    if not raw_top_k:
        top_k = 5
    else:
        try:
            top_k = int(raw_top_k)
        except ValueError:
            raise Problem("invalid-input") from None
    values = _search_values({"query": form.get("query") or "", "top_k": top_k})
    body = await search_route(request, library_id, values, library)
    return html(views.search_result_page(library_id, body))


@pages.get("/page/libraries/{library_id}/view")
def view_file(
    request: Request,
    library_id: str,
    path: str | None = None,
    start: str | None = None,
    end: str | None = None,
    back: str | None = None,
):
    library = request.app.state.libraries.get(library_id)
    path = checked_path(path)
    snapshot = Snapshot(library)
    if path not in snapshot.paths:
        raise Problem("path-not-found")
    sidebar = views.sidebar_html(library_id, snapshot.paths, marks_of(snapshot))
    back = safe_back(back)
    if path.startswith("raw/") and path.endswith(".md"):
        title, content = source_view(
            snapshot, library, library_id, path, start, end, network_service(request)
        )
    elif path.startswith("wiki/") and path.endswith(".md"):
        title, content = wiki_view(snapshot, library_id, path)
    elif path.endswith(".md"):
        title, content = markdown_view(snapshot, path)
    else:
        title, content = path.rsplit("/", 1)[-1], views.unsupported_body(path)
    return html(views.view_page(title, content, sidebar=sidebar, back=back))


def source_view(snapshot, library, library_id, path, start, end, service):
    source = raw_source_of(snapshot, path)
    text = snapshot.text(path)
    head, _ = frontmatter.split(text)
    try:
        fields = frontmatter.load(head)
    except FrontmatterError:
        fields = {}  # a head that cannot be read costs the meta block alone, not the body
    count = len(split_lines(source.body))
    highlight = line_range(start, end, count)
    body_html = render.source_body_html(source.body, line_offset=source.line_offset, highlight=highlight)
    title = source.title or path.rsplit("/", 1)[-1]
    page = views.source_page(head, body_html, title=title, status=source.status, fields=fields)
    try:
        records = library.sources()
    except LibraryError:
        records = []
    mine = next((record for record in records if record["path"] == path), None)
    if mine is not None:
        decisions, warning = management_rejections(service, library_id, [mine["source_id"]])
        if warning:
            page += f'<p class="warning-note">{warning}</p>'
        if decision := decisions.get(mine["source_id"]):
            page += views.rejection_notice(decision)
        others = [
            (record["source_id"], record["title"])
            for record in records
            if record["status"] == "current" and record["source_id"] != mine["source_id"]
        ]
        page += views.source_actions(library_id, mine["source_id"], mine["frontmatter"], others)
        page += views.source_danger_zone(library_id, mine["source_id"])
    back = views.view_url(library_id, path, start=start, end=end)
    return title, views.history_link(library_id, path, back=back) + page


def superseded_by_path(library, body):
    """The path of the source that superseded this one, for the result page; None when it is gone."""
    superseded_by = (body.get("source") or {}).get("superseded_by")
    if not superseded_by:
        return None
    try:
        return library.record(superseded_by)["path"]
    except LibraryError:
        return None


def page_library(request, library_id):
    """The library of a page route; 404 when there is none."""
    library = request.app.state.libraries.get(library_id)
    if library is None:
        raise Problem("library-not-found")
    return library


@pages.post("/page/libraries/{library_id}/sources/{source_id}/expire")
async def expire_page(request: Request, library_id: str, source_id: str):
    library = page_library(request, library_id)
    form = await form_text(request)
    replaced_by = _source_id(form["replaced_by"]) if form.get("replaced_by") else None
    valid_until = _date(form["valid_until"]) if form.get("valid_until") else None
    reason = _reason(form["reason"]) if form.get("reason") else None
    body = await run_in_threadpool(
        expire_source_with,
        request,
        library_id,
        source_id,
        library,
        replaced_by=replaced_by,
        valid_until=valid_until,
        reason=reason,
    )
    body["superseded_by_path"] = superseded_by_path(library, body)
    return html(views.source_result_page(library_id, "expire", body))


@pages.post("/page/libraries/{library_id}/sources/{source_id}/reinstate")
async def reinstate_page(request: Request, library_id: str, source_id: str):
    library = page_library(request, library_id)
    body = await run_in_threadpool(reinstate_source_with, request, library_id, source_id, library)
    body["superseded_by_path"] = superseded_by_path(library, body)
    return html(views.source_result_page(library_id, "reinstate", body))


@pages.post("/page/libraries/{library_id}/sources/{source_id}/validity")
async def validity_page(request: Request, library_id: str, source_id: str):
    library = page_library(request, library_id)
    form = await form_text(request)
    parsed = {
        "valid_from": _date(form["valid_from"]) if form.get("valid_from") else None,
        "valid_until": _date(form["valid_until"]) if form.get("valid_until") else None,
        "reason": _reason(form["reason"]) if form.get("reason") else None,
    }
    if not any(parsed.values()):
        raise Problem("invalid-input")
    body = await run_in_threadpool(
        update_source_validity_with, request, library_id, source_id, library, parsed
    )
    body["superseded_by_path"] = superseded_by_path(library, body)
    return html(views.source_result_page(library_id, "validity", body))


@pages.get("/page/libraries/{library_id}/sources/{source_id}/remove")
async def remove_confirm_page(request: Request, library_id: str, source_id: str):
    """The page that asks before the removal (LL-207): what goes away, which articles change."""
    library = request.app.state.libraries.get(library_id)
    record = library.record(source_id)  # 404 / 422 as the error page
    path = record["path"]
    fields = record["frontmatter"]

    def marked():
        return _mark_articles(library, path)[1::]

    affected, warnings = await run_in_threadpool(marked)
    title = fields.get("title") or path.rsplit("/", 1)[-1].removesuffix(".md")
    back = views.view_url(library_id, path)
    return html(
        views.remove_confirm_page(
            library_id,
            source_id,
            title,
            fields.get("lore_filename"),
            fields.get("lore_format") == "pdf",
            affected,
            warnings,
            back,
        )
    )


@pages.post("/page/libraries/{library_id}/sources/{source_id}/remove")
async def remove_page(request: Request, library_id: str, source_id: str):
    """The removal itself, only from the confirm page: a checkbox and a reason before it goes."""
    library = request.app.state.libraries.get(library_id)
    form = await form_text(request)
    if form.get("confirm") != "yes":
        raise Problem("invalid-input", detail="要勾“我知道这一步撤不回”才能删除")
    reason = _reason(form.get("reason"))
    body = await run_in_threadpool(remove_source_with, request, library_id, source_id, library, reason=reason)
    body["reason"] = reason
    return html(views.source_result_page(library_id, "remove", body))


def wiki_view(snapshot, library_id, path):
    try:
        text = snapshot.text(path)
        article = parse_article(text, posixpath.dirname(path))
    except (LibraryError, UnicodeDecodeError, CitationError, FrontmatterError):
        return markdown_view(snapshot, path)
    fields = article.frontmatter
    cached = {}

    def source_info(source_path):
        if source_path not in cached:
            try:
                source = make_raw_source(source_path, snapshot.data(source_path))
                cached[source_path] = (source.title, source.line_offset)
            except (LibraryError, UnicodeDecodeError, FrontmatterError, SourceFileError):
                cached[source_path] = (None, None)
        return cached[source_path]

    def load(source_path):
        try:
            return make_raw_source(source_path, snapshot.data(source_path))
        except (LibraryError, UnicodeDecodeError, FrontmatterError, SourceFileError):
            return None

    checked = verify_article(article, load)
    by_key = {check.citation.key: check for check in checked.checks}
    article_url = views.view_url(library_id, path)
    catalog = {}
    for kept in snapshot.paths:
        if kept.startswith("wiki/") and kept.endswith(".md"):
            slug = kept.rsplit("/", 1)[-1].removesuffix(".md")
            if slug != "_index":
                catalog.setdefault(slug, kept)

    def citation_for(key):
        check = by_key.get(key)
        if check is None:
            return None
        citation = check.citation
        file_line = check.file_line_start
        if file_line is None:
            _, offset = source_info(citation.path)
            file_line = citation.start_line + offset if offset is not None else None
        href = views.view_url(
            library_id,
            citation.path,
            start=citation.start_line,
            end=citation.end_line,
            back=article_url,
        )
        if file_line is not None:
            href += f"#L{file_line}"
        return href, citation.quote

    def wikilink_for(target, name):
        if target in catalog:
            return views.view_url(library_id, catalog[target])
        if target in snapshot.paths and target.startswith("wiki/") and target.endswith(".md"):
            return views.view_url(library_id, target)
        return None

    def link_for(href):
        if not href or href.startswith(("#", "/")) or SCHEME.match(href):
            return None
        target, separator, fragment = href.partition("#")
        if not target:
            return None
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        if resolved.startswith("wiki/") and resolved.endswith(".md"):
            rewritten = views.view_url(library_id, resolved)
            return rewritten + (f"#{fragment}" if separator else "")
        return None

    body_html = render.article_html(
        article.body,
        citation_for=citation_for,
        wikilink_for=wikilink_for,
        link_for=link_for,
    )
    rows = []
    for check in checked.checks:
        citation = check.citation
        source_title, _ = source_info(citation.path)
        rows.append(
            {
                "key": citation.key,
                "title": source_title or citation.path.rsplit("/", 1)[-1],
                "start_line": citation.start_line,
                "end_line": citation.end_line,
                "ok": check.ok,
                "code": check.code,
                "detail": check.detail,
                "href": views.view_url(
                    library_id,
                    citation.path,
                    start=citation.start_line,
                    end=citation.end_line,
                    back=article_url,
                ),
            }
        )
    content = (
        views.article_meta(fields, needs_recompile=needs_recompile(fields))
        + f"\n{body_html}\n"
        + views.citation_table(rows)
    )
    title = str(fields.get("title") or path.rsplit("/", 1)[-1].removesuffix(".md"))
    link = views.history_link(library_id, path, back=views.view_url(library_id, path))
    return title, link + content


def markdown_view(snapshot, path):
    try:
        text = snapshot.text(path)
    except (LibraryError, UnicodeDecodeError):
        raise Problem("invalid-source-file", path) from None
    head, body = frontmatter.split(text)
    title = path.rsplit("/", 1)[-1]
    try:
        fields = frontmatter.load(head)
        title = str(fields.get("title") or title)
    except FrontmatterError:
        pass
    return title, views.markdown_page(head, body)


@pages.get("/page/libraries/{library_id}/history")
async def history_page(request: Request, library_id: str, path: str | None = None, back: str | None = None):
    """The commits that changed one file, newest first, as the versions interface lists them.

    The file does not have to exist now: a removed file still has its history.
    """
    library = request.app.state.libraries.get(library_id)
    path = checked_path(path)
    back = safe_back(back)
    listing = await run_in_threadpool(history_listing, library, path, 100)
    return html(views.history_page(library_id, path, back, listing))


HISTORY_DIFF_LIMIT = 1000
HEX_TOKEN = re.compile(r"[0-9a-fA-F]{4,40}")


def _commit_index(commits, token):
    """The index in ``commits`` (newest first) of the commit ``token`` names, or None."""
    if re.fullmatch(r"[0-9]+", token):
        number = int(token)
        for index, entry in enumerate(commits):
            if entry.get("revision") == number:
                return index
    if HEX_TOKEN.fullmatch(token):
        lowered = token.lower()
        hits = [
            index for index, entry in enumerate(commits) if str(entry.get("commit") or "").startswith(lowered)
        ]
        if len(hits) == 1:
            return hits[0]
    return None


def _revision_label(entry):
    revision = entry.get("revision")
    if revision is not None:
        return f"第 {revision} 版"
    return f"提交 {str(entry.get('commit') or '')[:7]}"


def _revision_text(library, path, token):
    """The UTF-8 text of ``path`` at ``token``: empty when the file is not there at that
    revision, None when the file is not text."""
    try:
        answer = history_content(library, path, token)
    except Problem as error:
        if error.kind == "path-not-found":
            return ""
        raise
    if not isinstance(answer, dict):
        return None
    return answer.get("content") or ""


@pages.get("/page/libraries/{library_id}/history/diff")
async def history_diff_page(
    request: Request,
    library_id: str,
    path: str | None = None,
    revision: str | None = None,
    back: str | None = None,
):
    """The difference between one revision of one file and the revision before it, as plain
    text, computed from the two versions of the file."""
    library = request.app.state.libraries.get(library_id)
    path = checked_path(path)
    back = safe_back(back)
    if not revision:
        raise Problem("invalid-input")
    listing = await run_in_threadpool(history_listing, library, path, HISTORY_DIFF_LIMIT)
    commits = listing.get("commits") or []
    index = _commit_index(commits, revision)
    if index is not None:
        current = commits[index]
        after = await run_in_threadpool(_revision_text, library, path, current["commit"])
        previous = commits[index + 1] if index + 1 < len(commits) else None
    else:
        # A revision that did not change this file still has content; let history_content resolve
        # the token and answer the errors of a bad, missing or absent revision as its API does.
        answer = await run_in_threadpool(history_content, library, path, revision)
        if not isinstance(answer, dict):
            current, previous, after = {"revision": None, "commit": revision}, None, None
        else:
            current = {
                "revision": answer.get("revision"),
                "commit": answer.get("commit"),
                "committed_at": answer.get("committed_at"),
            }
            after = answer.get("content") or ""
            earlier = [
                entry
                for entry in commits
                if entry.get("revision") is not None
                and answer.get("revision") is not None
                and entry["revision"] < answer["revision"]
            ]
            previous = earlier[0] if earlier else None
    before = ""
    if after is not None and previous is not None:
        before = await run_in_threadpool(_revision_text, library, path, previous["commit"])
    if after is None or before is None:
        return html(
            views.history_diff_page(
                library_id,
                path,
                back,
                _revision_label(previous) if previous else "",
                _revision_label(current),
                "",
                note="这是二进制文件，不显示文本差异",
            )
        )
    current_label = _revision_label(current)
    previous_label = _revision_label(previous) if previous else "之前没有这个文件"
    diff_text = views.text_diff(before, after, previous_label, current_label)
    note = None if previous is not None else "这是最早的一版，之前没有这个文件。"
    return html(
        views.history_diff_page(library_id, path, back, previous_label, current_label, diff_text, note=note)
    )


@pages.get("/page/libraries/{library_id}/history/view")
async def revision_view(
    request: Request,
    library_id: str,
    path: str | None = None,
    revision: str | None = None,
    back: str | None = None,
):
    """One revision of one file, as that commit holds it, said not to be the current content.

    ``revision`` is the number of a revision of the library, or a commit id. The original of a
    PDF revision is answered as bytes, as a download.
    """
    library = request.app.state.libraries.get(library_id)
    path = checked_path(path)
    back = safe_back(back)
    if not revision:
        raise Problem("invalid-input")
    answer = await run_in_threadpool(history_content, library, path, revision)
    if not isinstance(answer, dict):
        answer.headers["Content-Disposition"] = f'attachment; filename="{path.rsplit("/", 1)[-1]}"'
        return secure(answer)
    snapshot = Snapshot(library)
    sidebar = views.sidebar_html(library_id, snapshot.paths, marks_of(snapshot))
    if not back:
        back = f"/page/libraries/{library_id}/history?{urlencode({'path': path})}"
    return html(views.revision_page(library_id, path, back, answer, sidebar))


# -- knowledge networks (issue #359) ------------------------------------------------------


def network_unavailable():
    return html(
        views.error_page(
            503,
            "network-unavailable",
            f"知识网未配置：需要设置 {NETWORK_DATABASE_VARIABLE}",
        ),
        503,
    )


def library_labels(hub, library_ids=()):
    """The display title of each registered library, by id, with the ids given as a fallback."""
    labels = {}
    try:
        records, _warnings = hub.libraries("all")
    except LibraryError:
        records = []
    for record in records:
        labels[record["id"]] = record.get("title") or record.get("name") or record["id"]
    for library_id in library_ids:
        labels.setdefault(library_id, library_id)
    return labels


def network_page_data(runtime, hub, network_id):
    network = runtime.service.get_network(network_id)
    selected_records = runtime.service.list_libraries(network_id)
    mappings = runtime.service.list_mappings(network_id)
    progress = runtime.service.pending_vote_progress(network_id)
    empty_status = {
        "network_id": network_id,
        "state": "paused",
        "generation": None,
        "latest_build": None,
        "documents": [],
    }
    status = runtime.index.status(network_id) if runtime.index is not None else empty_status
    updates = runtime.update_states(runtime.service.voted_mappings(network_id, include_selected=True), status)
    errors = {
        (doc["library_id"], doc["source_id"], doc["path"], doc["content_sha256"]): reason
        for doc in status["documents"]
        if doc["kind"] == "raw" and not doc["deleted_at"] and (reason := doc["error"] or doc["cleanup_error"])
    }
    for mapping in mappings:
        key = (mapping["library_id"], mapping["source_id"])
        mapping["vote_progress"] = progress.get((*key, mapping["version"]))
        mapping["index_update"] = updates.get(key)
        if mapping["index_update"] == "failed":
            mapping["index_error"] = errors.get((*key, mapping["path"], mapping["content_sha256"])) or (
                status["latest_build"] or {}
            ).get("error")
    labels = library_labels(hub, [item["library_id"] for item in selected_records])
    counts = Counter((m["library_id"], m["status"]) for m in mappings)
    selected = [
        {
            "library_id": item["library_id"],
            "label": labels.get(item["library_id"], item["library_id"]),
            "approved": counts[item["library_id"], "approved"],
            "pending": counts[item["library_id"], "pending"],
            "is_default": item["is_default"],
        }
        for item in selected_records
    ]
    active, _warnings = hub.libraries("active")
    selected_ids = {item["library_id"] for item in selected_records}
    choices = [
        {"id": record["id"], "title": record.get("title") or record["name"], "name": record["name"]}
        for record in active
        if record["id"] not in selected_ids
    ]
    return {
        "network": network,
        "labels": labels,
        "selected": selected,
        "choices": choices,
        "pending": [m for m in mappings if m["status"] == "pending"],
        "approved": [m for m in mappings if m["status"] == "approved"],
        "status": status,
    }


def network_graph_data(runtime, hub, network_id):
    network = runtime.service.get_network(network_id)
    labels = library_labels(hub, [item["library_id"] for item in runtime.service.list_libraries(network_id)])
    if runtime.index is None:
        status = {
            "network_id": network_id,
            "state": "paused",
            "generation": None,
            "latest_build": None,
            "documents": [],
        }
        detail = runtime.lightrag_error or "LightRAG 未配置"
        return {
            "network": network,
            "status": status,
            "state": "failed",
            "why": "lightrag",
            "detail": detail,
            "labels": labels,
            "index_error": detail,
        }
    status = runtime.index.status(network_id)
    build = status["latest_build"]
    if build is None:
        return {
            "network": network,
            "status": status,
            "state": "empty",
            "why": "not-built",
            "labels": labels,
        }
    if build["status"] == "running":
        return {
            "network": network,
            "status": status,
            "state": "running",
            "why": "build",
            "labels": labels,
        }
    if build["status"] != "succeeded" or status["state"] != "ready":
        return {
            "network": network,
            "status": status,
            "state": "failed",
            "why": "build",
            "labels": labels,
        }
    try:
        payload = runtime.index.lightrag.graph_data()
    except LightRAGError as error:
        return {
            "network": network,
            "status": status,
            "state": "failed",
            "why": "lightrag",
            "detail": str(error),
            "labels": labels,
        }
    mappings = runtime.service.list_mappings(network_id, status="approved")
    # Every node and edge is also verified against the personal library as it is now (issue
    # #533): a deleted or expired source stops showing even while the remote index still
    # holds its old extraction, and the verification results are shared within this request.
    query = NetworkQueryService(runtime.service.conninfo, runtime.service.libraries, runtime.index.lightrag)
    verify = query.graph_verifier(network_id)
    graph = network_graph.assemble_graph(status["documents"], mappings, payload, verify=verify)
    if not graph["nodes"]:
        return {
            "network": network,
            "status": status,
            "state": "empty",
            "why": "graph",
            "labels": labels,
        }
    return {
        "network": network,
        "status": status,
        "state": "ready",
        "why": None,
        "labels": labels,
        "graph": graph,
    }


def _page_number(raw, default):
    if raw is None or raw == "":
        return default
    if not (raw.isascii() and raw.isdigit()):
        raise Problem("invalid-input")
    number = int(raw)
    if not 1 <= number <= network_graph.MOST_PAGE:
        raise Problem("invalid-input")
    return number


@pages.get("/page/networks")
async def networks_page(request: Request):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    networks = await run_in_threadpool(runtime.service.list_networks)
    deleted = await run_in_threadpool(network_deleted_feedbacks, runtime, request)
    return html(views.networks_page(networks, deleted_feedbacks=deleted))


def network_deleted_feedbacks(runtime, request):
    """Every deleted network that still has pending cleanup, from the persistent record (issue #487).

    The page shows the section with or without any query parameter: the record
    (``network_index_cleanup`` rows of networks whose row is gone) is the only source, so a
    plain revisit lists the same failed reasons and remaining items. The query never states
    an outcome. The only exception is the redirect of a delete or retry that just ran: it
    carries an opaque token that names a run result held in this process's memory — the
    trusted ``elapsed_ms`` of that one call — never a number from the URL itself. The token
    is consumed on first read, so a refresh or a forged value shows nothing.
    """
    if runtime.index is None:
        return []
    try:
        groups = runtime.index.deleted_network_cleanups()
    except NetworkError:
        return []
    feedbacks = [
        {"network_id": group["network_id"], "pending": group["pending"], "run": None} for group in groups
    ]
    run = pop_cleanup_run(request, request.query_params.get("run"))
    if run is not None:
        try:
            runtime.service.get_network(run["network_id"])
        except NetworkError:
            entry = next((one for one in feedbacks if one["network_id"] == run["network_id"]), None)
            if entry is None:
                entry = {"network_id": run["network_id"], "pending": [], "run": None}
                feedbacks.insert(0, entry)
            entry["run"] = run
    return feedbacks


RUN_TOKEN = re.compile(r"\A[0-9a-f]{32}\Z")


def pop_cleanup_run(request, token):
    """The remembered outcome of the delete or retry this page was redirected from, once.

    Only a token this process handed out names anything; the URL number itself is never
    trusted, and the entry is removed when read, so a refresh repeats nothing.
    """
    if not token or not RUN_TOKEN.fullmatch(token):
        return None
    runs = getattr(request.app.state, "network_cleanup_runs", None)
    if runs is None:
        return None
    return runs.pop(token, None)


def remember_cleanup_run(request, network_id, items):
    """Hold the outcome of one cleanup call for its redirect, keyed by an opaque token."""
    runs = getattr(request.app.state, "network_cleanup_runs", None)
    if runs is None:
        runs = request.app.state.network_cleanup_runs = {}
    if len(runs) > 64:
        runs.clear()
    token = uuid4().hex
    runs[token] = {
        "network_id": network_id,
        "items": len(items),
        "elapsed_ms": sum(item["elapsed_ms"] for item in items),
    }
    return token


@pages.post("/page/networks/deleted/{network_id}/cleanup")
async def network_deleted_cleanup_page(request: Request, network_id: str):
    """Retry the cleanup of one pending copy a deleted network left behind (issue #487).

    The form names the item with the deleted network's id, the generation and the item key,
    and the service processes exactly that one recorded row through the per-item path of a
    full run (issue #486), binding and claimant checks included. A missing or unmatched
    name — a stale, forged or already finished key — or a network that still exists is
    refused whole, so a retry never widens its scope.
    """
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    if runtime.index is None:
        return _lightrag_unavailable()
    form = await form_text(request)
    raw_generation = (form.get("generation") or "").strip()
    item_key = (form.get("item_key") or "").strip()
    if not raw_generation.isdigit() or not item_key:
        raise Problem("invalid-input")
    try:
        item = await run_in_threadpool(
            runtime.index.cleanup_deleted_network_item,
            network_id,
            int(raw_generation),
            item_key,
        )
    except NetworkError as error:
        return network_problem_response(error)
    query = urlencode(
        {
            "deleted": network_id,
            "run": remember_cleanup_run(request, network_id, [item]),
        }
    )
    return RedirectResponse(f"/page/networks?{query}", status_code=303)


@pages.get("/page/networks/{network_id}/delete")
async def network_delete_confirm_page(request: Request, network_id: str):
    """The confirmation of deleting one knowledge network (issue #487)."""
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    network = await run_in_threadpool(runtime.service.get_network, network_id)
    members = await run_in_threadpool(runtime.service.list_libraries, network_id)
    labels = await run_in_threadpool(
        library_labels, request.app.state.hub, [one["library_id"] for one in members]
    )
    libraries = [
        {"library_id": one["library_id"], "label": labels.get(one["library_id"], one["library_id"])}
        for one in members
    ]
    return html(views.network_delete_confirm_page(network, libraries))


@pages.post("/page/networks/{network_id}/delete")
async def network_delete_page(request: Request, network_id: str):
    """Delete one knowledge network through the index service, then report its cleanup (issue #487).

    The submission carries the network id again and the service locks and verifies that exact
    row, so a repeated submission, a stale form or a recreated same-named network is refused
    with ``network-not-found`` instead of deleting anything else. The server also demands the
    explicit ``confirm=yes`` itself: a missing or other value is refused with
    ``invalid-input`` before anything runs. Only after the delete
    transaction commits does the service run the recorded cleanup, whose per-item outcome is
    reported on the list page.
    """
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    if runtime.index is None:
        return _lightrag_unavailable()
    form = await form_text(request)
    if (form.get("network_id") or "") != network_id or (form.get("confirm") or "") != "yes":
        raise Problem("invalid-input")
    updates = BackgroundTasks()
    try:
        result = await run_in_threadpool(
            runtime.index.delete_network,
            network_id,
            on_activated=lambda release: updates.add_task(runtime.update_activated, release),
        )
    except NetworkError as error:
        return network_problem_response(error)
    # The list page finds the pending cleanup in the persistent record; the redirect's token
    # only names this call's outcome, held in memory, never a number from the URL.
    query = urlencode(
        {
            "deleted": network_id,
            "run": remember_cleanup_run(request, network_id, result.get("cleanup") or []),
        }
    )
    return RedirectResponse(f"/page/networks?{query}", status_code=303, background=updates)


@pages.post("/page/networks")
async def create_network_page(request: Request):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    form = await form_text(request)
    network = await run_in_threadpool(runtime.service.create_network, form.get("name") or "")
    return RedirectResponse(f"/page/networks/{network['id']}", status_code=303)


def network_upload_feedback(runtime, labels, network_id, params):
    """The outcome of an upload this page sent here, read from the mapping it names.

    Only a mapping of this network and one of its selected libraries is shown, so the notice
    states the real status (pending or approved) even when the same upload is repeated.
    """
    library_id = params.get("library")
    source_id = params.get("uploaded")
    if not library_id or not source_id:
        return None
    try:
        mapping = runtime.service.locate(network_id, library_id, source_id=source_id)
    except NetworkError:
        return None
    if mapping is None:
        return None
    return {
        "library_id": mapping["library_id"],
        "label": labels.get(mapping["library_id"], mapping["library_id"]),
        "status": mapping["status"],
        "saved": params.get("saved") == "1",
    }


def network_remove_feedback(runtime, hub, network_id, params):
    """The cleanup state of a library this page removed or tried to remove (issue #465).

    The state is read from the recorded document rows, so a refresh shows the same outcome with
    its per-item errors and durations. A library the network selects again reports no rows.
    """
    library_id = params.get("removed")
    if not library_id or runtime.index is None:
        return None
    try:
        documents = runtime.index.removed_library_cleanup(network_id, library_id)
    except NetworkError:
        documents = []
    outcome = params.get("outcome")
    if not documents and outcome != "none":
        return None
    labels = library_labels(hub, [library_id])
    return {
        "library_id": library_id,
        "label": labels.get(library_id, library_id),
        "documents": documents,
        "outcome": outcome,
    }


@pages.get("/page/networks/{network_id}")
async def network_management_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    data = await run_in_threadpool(network_page_data, runtime, request.app.state.hub, network_id)
    feedback = await run_in_threadpool(
        network_upload_feedback, runtime, data["labels"], network_id, request.query_params
    )
    remove_feedback = await run_in_threadpool(
        network_remove_feedback, runtime, request.app.state.hub, network_id, request.query_params
    )
    return html(
        views.network_page(
            data["network"],
            data["labels"],
            data["selected"],
            data["choices"],
            data["pending"],
            data["status"],
            approved=data["approved"],
            index_error=runtime.lightrag_error if runtime.index is None else None,
            upload_feedback=feedback,
            remove_feedback=remove_feedback,
        )
    )


@pages.post("/page/networks/{network_id}/upload")
async def network_upload_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    await run_in_threadpool(runtime.service.get_network, network_id)
    form = await streamed_form(request, request.app.state.settings.max_upload_bytes)
    try:
        upload = form.uploads.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise Problem("invalid-input")
        limit = upload_byte_limit(upload.filename, request.app.state.settings.max_upload_bytes)
        data = await read_upload(upload, limit)
        if form.over_limit:
            raise Problem("source-too-large")
        result = await run_in_threadpool(
            direct_upload,
            runtime.service,
            network_id,
            upload.filename,
            upload_kind(form),
            data,
            upload_lore_fields(form),
            max_upload_bytes=request.app.state.settings.max_upload_bytes,
        )
    finally:
        await form.close()
    query = urlencode(
        {
            "uploaded": result["source"]["id"],
            "library": result["library_id"],
            "saved": "1" if result["created"] else "0",
        }
    )
    return RedirectResponse(f"/page/networks/{network_id}?{query}", status_code=303)


@pages.post("/page/networks/{network_id}/libraries")
async def network_select_library_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    form = await form_text(request)
    selection = await run_in_threadpool(
        runtime.service.select_library, network_id, form.get("library_id") or ""
    )
    approved = [mapping for mapping in selection["added"] if mapping["status"] == "approved"]
    task = None
    if selection["first"] and approved and runtime.index is not None:
        task = BackgroundTask(runtime.index.update_selected, approved)
    return RedirectResponse(f"/page/networks/{network_id}", status_code=303, background=task)


@pages.post("/page/networks/{network_id}/refresh")
async def network_refresh_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    await run_in_threadpool(runtime.service.refresh, network_id)
    return RedirectResponse(f"/page/networks/{network_id}", status_code=303)


@pages.post("/page/networks/{network_id}/approve")
async def network_approve_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    form = await form_text(request)
    raw_version = (form.get("version") or "").strip()
    if not raw_version.isdigit():
        raise Problem("invalid-input")
    result = await run_in_threadpool(
        runtime.service.approve_with_result,
        network_id,
        form.get("library_id") or "",
        form.get("source_id") or "",
        int(raw_version),
    )
    task = BackgroundTask(runtime.update_activated, result) if result["activated_network_ids"] else None
    return RedirectResponse(f"/page/networks/{network_id}", status_code=303, background=task)


@pages.post("/page/networks/{network_id}/retry-source")
async def network_retry_source_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    if runtime.index is None:
        return html(
            views.error_page(503, "lightrag-unconfigured", runtime.lightrag_error or "LightRAG 未配置"), 503
        )
    form = await form_text(request)
    version = (form.get("version") or "").strip()
    if not version.isdigit():
        raise Problem("invalid-input")
    await run_in_threadpool(
        runtime.retry_update,
        network_id,
        form.get("library_id") or "",
        form.get("source_id") or "",
        int(version),
    )
    return RedirectResponse(f"/page/networks/{network_id}", status_code=303)


@pages.post("/page/networks/{network_id}/reject")
async def network_reject_page(request: Request, network_id: str):
    """Reject one pending source with a reason (issue #475); the reason is required."""
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    form = await form_text(request)
    raw_version = (form.get("version") or "").strip()
    if not raw_version.isdigit():
        raise Problem("invalid-input")
    reason = (form.get("reason") or "").strip()
    if not reason:
        raise Problem("invalid-input", detail="请填写拒绝原因。")
    await run_in_threadpool(
        runtime.service.reject,
        network_id,
        form.get("library_id") or "",
        form.get("source_id") or "",
        int(raw_version),
        reason,
    )
    return RedirectResponse(f"/page/networks/{network_id}", status_code=303)


@pages.post("/page/networks/{network_id}/rebuild")
async def network_rebuild_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    if runtime.index is None:
        return html(
            views.error_page(
                503,
                "lightrag-unconfigured",
                runtime.lightrag_error or "LightRAG 未配置",
            ),
            503,
        )
    await run_in_threadpool(runtime.index.rebuild, network_id)
    return RedirectResponse(f"/page/networks/{network_id}", status_code=303)


def _lightrag_unavailable():
    return html(
        views.error_page(
            503,
            "lightrag-unconfigured",
            "LightRAG 未配置，无法清理本网的索引副本",
        ),
        503,
    )


@pages.get("/page/networks/{network_id}/libraries/{library_id}/remove")
async def network_remove_library_confirm_page(request: Request, network_id: str, library_id: str):
    """The confirmation of removing one ordinary associated library (issue #465)."""
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    members = await run_in_threadpool(runtime.service.list_libraries, network_id)
    membership = next((one for one in members if one["library_id"] == library_id), None)
    if membership is None:
        return network_problem_response(NetworkError("library-not-selected", library_id))
    if membership["is_default"]:
        return network_problem_response(NetworkError("default-upload-library", library_id))
    labels = await run_in_threadpool(library_labels, request.app.state.hub, [library_id])
    network = await run_in_threadpool(runtime.service.get_network, network_id)
    return html(views.network_remove_confirm_page(network, library_id, labels.get(library_id, library_id)))


@pages.post("/page/networks/{network_id}/libraries/{library_id}/remove")
async def network_remove_library_page(request: Request, network_id: str, library_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    if runtime.index is None:
        return _lightrag_unavailable()
    updates = BackgroundTasks()
    try:
        result = await run_in_threadpool(
            runtime.index.remove_library,
            network_id,
            library_id,
            on_activated=lambda release: updates.add_task(runtime.update_activated, release),
        )
    except NetworkError as error:
        return network_problem_response(error)
    outcome = "removed" if result["removed"] else "none"
    query = urlencode({"removed": library_id, "outcome": outcome})
    return RedirectResponse(f"/page/networks/{network_id}?{query}", status_code=303, background=updates)


@pages.post("/page/networks/{network_id}/cleanup")
async def network_cleanup_page(request: Request, network_id: str):
    """Retry the cleanup of a removed library's remaining index documents (issue #465)."""
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    if runtime.index is None:
        return _lightrag_unavailable()
    form = await form_text(request)
    library_id = form.get("library_id") or ""
    try:
        await run_in_threadpool(runtime.index.cleanup_removed_library, network_id, library_id)
    except NetworkError as error:
        return network_problem_response(error)
    query = urlencode({"removed": library_id})
    return RedirectResponse(f"/page/networks/{network_id}?{query}", status_code=303)


@pages.get("/page/networks/{network_id}/graph")
async def network_graph_page(request: Request, network_id: str):
    runtime = await run_in_threadpool(network_runtime, request)
    if runtime is None:
        return network_unavailable()
    params = request.query_params
    node_limit = _page_number(params.get("nodes"), network_graph.NODE_PAGE)
    neighbor_limit = _page_number(params.get("neighbors"), network_graph.NEIGHBOR_PAGE)
    expanded = params.get("node") or None
    data = await run_in_threadpool(network_graph_data, runtime, request.app.state.hub, network_id)
    return html(
        views.network_graph_page(
            data,
            node_limit=node_limit,
            expanded=expanded,
            neighbor_limit=neighbor_limit,
        )
    )


@pages.get("/page/static/{name}")
def static_file(name: str):
    media = STATIC_FILES.get(name)
    if media is None:
        raise Problem("path-not-found")
    try:
        content = (STATIC_DIR / name).read_bytes()
    except OSError:
        raise Problem("path-not-found") from None
    return secure(Response(content, media_type=media))


def register(app):
    """Hang the pages on ``app``, outside its OpenAPI document."""
    app.include_router(pages)
