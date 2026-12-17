"""Knowledge pipeline routes (LL-F19, LL-F20, LL-F22) and raw source routes (LL-F18).

Contracts: specs/contracts/raw-source-ingestion.openapi.json and knowledge-pipeline.openapi.json.
"""

import asyncio
import json
import re
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from lore_library import sources
from lore_library.knowledge.service import KnowledgeService
from lore_library.problems import Problem

LIBRARIES = "/v1/libraries/{library_id}"
MAX_BYTES = sources.MAX_BYTES
UPLOAD_DEADLINE = 15  # seconds for receiving one upload body, counted from request admission
FILE_NAME = re.compile(r"^[0-9]{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")


def invalid():
    raise Problem("invalid-input")


async def integer(request, name, default, minimum, maximum):
    raw = request.query_params.getlist(name)
    if not raw:
        return default
    if len(raw) != 1 or not re.fullmatch(r"[0-9]+", raw[0]):
        invalid()
    value = int(raw[0])
    if not minimum <= value <= maximum:
        invalid()
    return value


async def json_body(request: Request, allowed: set[str], required: set[str]):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() not in (
        "",
        "application/json",
    ):
        invalid()
    try:
        values = json.loads((await request.body()).decode("utf-8"))
    except ValueError:
        invalid()
    if not isinstance(values, dict) or not required <= set(values) or set(values) - allowed:
        invalid()
    return values


def service(request: Request) -> KnowledgeService:
    return request.app.state.knowledge


Service = Annotated[KnowledgeService, Depends(service)]


# -- LL-F18: raw sources ---------------------------------------------------
async def upload_body(request: Request):
    """Receive at most MAX_BYTES of the body within UPLOAD_DEADLINE seconds.

    A longer or stalled body is rejected and its connection closed: the rest of the request is
    neither read nor buffered.
    """
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != "application/octet-stream" or encoding not in ("", "identity"):
        raise Problem("unsupported-media-type")
    declared = request.headers.get("content-length")
    if declared and (not declared.isdigit() or int(declared) > MAX_BYTES):
        raise Problem("source-too-large", close=True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + UPLOAD_DEADLINE
    chunks, received = [], 0
    try:
        async with asyncio.timeout_at(deadline):
            async for chunk in request.stream():
                if loop.time() > deadline:
                    raise Problem("upload-timeout", close=True)
                received += len(chunk)
                if received > MAX_BYTES:
                    raise Problem("source-too-large", close=True)
                chunks.append(chunk)
    except (TimeoutError, ClientDisconnect):
        raise Problem("upload-timeout", close=True) from None
    return b"".join(chunks)


async def filename_parameter(request: Request):
    values = request.query_params.getlist("filename")
    if len(values) != 1 or set(request.query_params) - {"filename"}:
        invalid()
    return values[0]


Body = Annotated[bytes, Depends(upload_body)]
Filename = Annotated[str, Depends(filename_parameter)]


def register(app, *, repository, knowledge, store):
    # `repository()` is resolved per request: the app state is attached at startup.

    @app.post(LIBRARIES + "/sources", status_code=201, operation_id="createSource")
    async def create_source(library_id: UUID, request: Request, data: Body, filename: Filename):
        """Upload an original, or submit one as an external Agent (LL #62).

        ``Submission: agent`` marks an Agent's explicit request to save. Such a request carries
        ``Digest: sha-256=<hex>`` of the bytes; a mismatch stores nothing. A retry of bytes the
        library already holds returns the stored original. The way an original was provided and its
        digest are reported in response headers: the stored record is a closed contract and has no
        field for them.
        """
        if request.headers.get("submission", "direct").strip().lower() not in sources.PROVISIONS:
            raise Problem("invalid-input")
        outcome = await run_in_threadpool(
            sources.intake,
            repository(),
            store(),
            library_id,
            filename,
            data,
            provision=request.headers.get("submission", "direct").strip().lower(),
            save=True,
            declared_digest=request.headers.get("digest"),
        )
        record = outcome["source"]
        return JSONResponse(
            record,
            status_code=201,
            headers={
                "Location": f"{LIBRARIES.format(library_id=library_id)}/sources/{record['id']}",
                "Provision": outcome["provision"],
                "Source-Digest": record["sha256"],
                "Source-Reused": str(outcome["reused"]).lower(),
            },
        )

    @app.get(LIBRARIES + "/sources", operation_id="listSources")
    async def list_sources(library_id: UUID, request: Request):
        limit = await integer(request, "limit", 50, 1, 100)
        offset = await integer(request, "offset", 0, 0, 2147483647)
        return await run_in_threadpool(sources.list_sources, repository(), library_id, limit, offset)

    @app.get(LIBRARIES + "/sources/{source_id}", operation_id="getSource")
    async def get_source(library_id: UUID, source_id: UUID):
        return await run_in_threadpool(sources.get_source, repository(), library_id, source_id)

    @app.get(LIBRARIES + "/sources/{source_id}/content", operation_id="readSourceContent")
    async def read_source(library_id: UUID, source_id: UUID):
        _, data = await run_in_threadpool(sources.load_source, repository(), store(), library_id, source_id)
        return PlainTextResponse(data, media_type="application/octet-stream")

    # -- LL-F22: source resolution -----------------------------------------
    @app.post(LIBRARIES + "/sources/resolve", operation_id="resolveSource")
    async def resolve_source(library_id: UUID, request: Request, knowledge: Service):
        values = await json_body(request, {"source_ref", "context_lines"}, {"source_ref"})
        context = values.get("context_lines", 0)
        if not isinstance(context, int) or isinstance(context, bool) or not 0 <= context <= 20:
            invalid()
        return await run_in_threadpool(knowledge.resolve, library_id, values["source_ref"], context)

    # -- LL-F19: AI Wiki ----------------------------------------------------
    @app.get(LIBRARIES + "/wiki", operation_id="listWiki")
    async def list_wiki(library_id: UUID, knowledge: Service):
        return await run_in_threadpool(knowledge.list_articles, library_id)

    @app.post(LIBRARIES + "/wiki/generate", operation_id="generateWiki")
    async def generate_wiki(library_id: UUID, knowledge: Service):
        return await run_in_threadpool(knowledge.generate, library_id)

    @app.get(LIBRARIES + "/wiki/", include_in_schema=False, operation_id="readWikiIndex")
    async def read_wiki_index(library_id: UUID):
        invalid()  # the Wiki listing is GET /wiki; an empty filename is not an article name

    @app.get(LIBRARIES + "/wiki/{filename}", operation_id="readWikiArticle")
    async def read_wiki(library_id: UUID, filename: str, knowledge: Service):
        if not FILE_NAME.match(filename):
            invalid()
        content = await run_in_threadpool(knowledge.read_article, library_id, filename)
        return PlainTextResponse(content, media_type="text/markdown")

    # -- LL-F20: index and retrieval ---------------------------------------
    @app.get(LIBRARIES + "/index", operation_id="getIndex")
    async def get_index(library_id: UUID, knowledge: Service):
        await run_in_threadpool(knowledge.require_library, library_id)
        return await run_in_threadpool(knowledge.index_status, library_id)

    @app.post(LIBRARIES + "/index", operation_id="buildIndex")
    async def build_index(library_id: UUID, knowledge: Service):
        return await run_in_threadpool(knowledge.build_index, library_id)

    @app.post(LIBRARIES + "/search", operation_id="search")
    async def search(library_id: UUID, request: Request, knowledge: Service):
        values = await json_body(request, {"query", "top_k"}, {"query"})
        query, top_k = values["query"], values.get("top_k", 5)
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query) > 500
            or not isinstance(top_k, int)
            or isinstance(top_k, bool)
            or not 1 <= top_k <= 20
        ):
            invalid()
        return await run_in_threadpool(knowledge.search, library_id, query.strip(), top_k)

    @app.post(LIBRARIES + "/ask", operation_id="ask")
    async def ask(library_id: UUID, request: Request, knowledge: Service):
        values = await json_body(request, {"question"}, {"question"})
        question = values["question"]
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            invalid()
        return await run_in_threadpool(knowledge.ask, library_id, question.strip())
