"""Knowledge pipeline routes (LL-F19, LL-F20, LL-F22), raw source routes (LL-F18), the personal
lifecycle routes (LL #50 B1: source replacement and removal, direct Wiki mutation) and the personal
knowledge query (LL #52 C1/C2).

Contracts: specs/contracts/raw-source-ingestion.openapi.json and knowledge-pipeline.openapi.json;
the lifecycle routes follow the not yet served knowledge-lifecycle candidate and the query the
personal-knowledge-agent schema; both stay out of the served OpenAPI document until promoted.
"""

import asyncio
import json
import re
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool
from starlette.convertors import Convertor, register_url_convertor
from starlette.requests import ClientDisconnect

from lore_library import sources, submission
from lore_library.knowledge.service import KnowledgeService
from lore_library.knowledge.wiki import MAX_ARTICLE_BYTES
from lore_library.problems import Problem

LIBRARIES = "/v1/libraries/{library_id}"
MAX_BYTES = sources.MAX_BYTES
UPLOAD_DEADLINE = 15  # seconds for receiving one upload body, counted from request admission
FILE_NAME = re.compile(r"^[0-9]{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
SOURCE = "{source_id:uuid}"  # a source is named only by a UUID; siblings keep their own methods
ARTICLE = "{filename:article}"


class ArticleName(Convertor[str]):
    """Path convertor of a Wiki article name: the mutation routes claim only addresses that can
    name an article, so sibling operations (POST /wiki/generate) keep their own method set."""

    regex = FILE_NAME.pattern.removeprefix("^").removesuffix("$")

    def convert(self, value):
        return value

    def to_string(self, value):
        return str(value)


register_url_convertor("article", ArticleName())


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
    """Receive at most MAX_BYTES of a source upload within UPLOAD_DEADLINE seconds."""
    return await receive(request, "application/octet-stream", MAX_BYTES, "source-too-large")


async def intake_body(request: Request):
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media == submission.MEDIA:
        return await receive(request, media, submission.ENVELOPE_LIMIT, "source-too-large")
    return await upload_body(request)


async def article_body(request: Request):
    """Receive at most MAX_ARTICLE_BYTES of Markdown within UPLOAD_DEADLINE seconds."""
    return await receive(request, "text/markdown", MAX_ARTICLE_BYTES, "wiki-article-too-large")


async def receive(request, media_type, max_bytes, too_large):
    """Receive at most ``max_bytes`` of the body within UPLOAD_DEADLINE seconds.

    A longer or stalled body is rejected and its connection closed: the rest of the request is
    neither read nor buffered.
    """
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media != media_type or encoding not in ("", "identity"):
        raise Problem("unsupported-media-type")
    declared = request.headers.get("content-length")
    if declared and (not declared.isdigit() or int(declared) > max_bytes):
        raise Problem(too_large, close=True)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + UPLOAD_DEADLINE
    chunks, received = [], 0
    try:
        async with asyncio.timeout_at(deadline):
            async for chunk in request.stream():
                if loop.time() > deadline:
                    raise Problem("upload-timeout", close=True)
                received += len(chunk)
                if received > max_bytes:
                    raise Problem(too_large, close=True)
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
Article = Annotated[bytes, Depends(article_body)]
Filename = Annotated[str, Depends(filename_parameter)]
CHANGE_FIELDS = {"upserts", "deletes"}


def if_match(request):
    """The precondition of a lifecycle or Wiki mutation: absent, or exactly one strong decimal ETag."""
    values = request.headers.getlist("if-match")
    return None if not values else ", ".join(values)  # several headers are never one strong tag


def check_article(content):
    """An owner-written article is non-blank UTF-8 Markdown text without NUL, at most MAX_ARTICLE_BYTES."""
    if not isinstance(content, str) or not content.strip() or "\0" in content:
        raise Problem("invalid-input")
    try:
        size = len(content.encode("utf-8"))
    except UnicodeError:  # lone surrogates are not text PostgreSQL can store
        raise Problem("invalid-input") from None
    if size > MAX_ARTICLE_BYTES:
        raise Problem("wiki-article-too-large")
    return content


def decode_article(data):
    try:
        return check_article(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise Problem("invalid-input") from None


AFFECTED_ARTICLES = "Affected-Articles"


def lifecycle_response(state, knowledge, library_id, source_id):
    """The lifecycle state with its ETag, and how many stored Wiki articles cite this original.

    The count travels in a header: the lifecycle body is a closed contract. It says what a removal
    leaves behind without exposing any content.
    """
    cited = knowledge.affected_articles(library_id, source_id)
    return JSONResponse(state, headers={"ETag": f'"{state["revision"]}"', AFFECTED_ARTICLES: str(cited)})


def mutation_response(result):
    state, index, error = result
    body = {"state": state, "index_current": bool(index and index["current"]), "index_error": error}
    return JSONResponse(body, headers={"ETag": f'"{state["knowledge_revision"]}"'})


def register(app, *, repository, knowledge, store):
    # `repository()` is resolved per request: the app state is attached at startup.

    @app.post(LIBRARIES + "/sources", status_code=201, operation_id="createSource")
    async def create_source(
        library_id: UUID, request: Request, data: Annotated[bytes, Depends(intake_body)], filename: Filename
    ):
        """Upload an original, or submit one as an external Agent (LL #62).

        Legacy agent submissions accept an optional digest. The opt-in agent-verified
        envelope requires an explicit save, original digest and verified statement list.
        The stored record remains unchanged.
        """
        mode, data, count, origin = await run_in_threadpool(submission.check, request.headers, data)
        outcome = await run_in_threadpool(
            sources.intake,
            repository(),
            store(),
            library_id,
            filename,
            data,
            provision=mode,
            origin=origin,
            verified_statements=count,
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
                **({"Verified-Statements": str(count)} if count is not None else {}),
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

    # -- LL #50 B1: source lifecycle (candidate contract, not served) ------
    @app.get(
        LIBRARIES + "/sources/" + SOURCE + "/lifecycle",
        include_in_schema=False,
        operation_id="getSourceLifecycle",
    )
    async def source_lifecycle(library_id: UUID, source_id: UUID, knowledge: Service):
        state = await run_in_threadpool(sources.get_lifecycle, repository(), library_id, source_id)
        return await run_in_threadpool(lifecycle_response, state, knowledge, library_id, source_id)

    @app.post(
        LIBRARIES + "/sources/" + SOURCE + "/versions",
        status_code=201,
        include_in_schema=False,
        operation_id="replaceSource",
    )
    async def replace_source(
        library_id: UUID, source_id: UUID, request: Request, data: Body, filename: Filename
    ):
        record, etag = await run_in_threadpool(
            sources.replace, repository(), store(), library_id, source_id, filename, data, if_match(request)
        )
        return JSONResponse(
            record,
            status_code=201,
            headers={
                "ETag": etag,
                "Location": f"{LIBRARIES.format(library_id=library_id)}/sources/{record['id']}",
            },
        )

    @app.delete(LIBRARIES + "/sources/" + SOURCE, include_in_schema=False, operation_id="removeLocalSource")
    async def remove_source(library_id: UUID, source_id: UUID, request: Request, knowledge: Service):
        state = await run_in_threadpool(knowledge.remove_source, library_id, source_id, if_match(request))
        return await run_in_threadpool(lifecycle_response, state, knowledge, library_id, source_id)

    @app.get(
        LIBRARIES + "/sources/{source_id}/provenance",
        include_in_schema=False,
        operation_id="readSourceProvenance",
    )
    async def read_provenance(library_id: UUID, source_id: UUID):
        return await run_in_threadpool(sources.provenance, repository(), store(), library_id, source_id)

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

    # -- LL #50 B1: direct Wiki mutation (candidate contract, not served) --
    # Registered before /wiki/{filename}: "lifecycle" is the knowledge state, never an article.
    @app.get(LIBRARIES + "/wiki/lifecycle", include_in_schema=False, operation_id="getKnowledgeLifecycle")
    async def knowledge_lifecycle(library_id: UUID, knowledge: Service):
        state = await run_in_threadpool(knowledge.knowledge_state, library_id)
        return JSONResponse(state, headers={"ETag": f'"{state["knowledge_revision"]}"'})

    @app.post(LIBRARIES + "/wiki/changes", include_in_schema=False, operation_id="applyWikiChanges")
    async def apply_wiki_changes(library_id: UUID, request: Request, knowledge: Service):
        values = await json_body(request, CHANGE_FIELDS, CHANGE_FIELDS)
        upserts, deletes = values["upserts"], values["deletes"]
        if not isinstance(upserts, dict) or not isinstance(deletes, list):
            invalid()
        if any(not FILE_NAME.match(name) for name in upserts) or not all(
            isinstance(name, str) and FILE_NAME.match(name) for name in deletes
        ):
            invalid()
        if len(set(deletes)) != len(deletes) or set(deletes) & set(upserts):
            invalid()  # one change set names each article once, as an edit or as a removal
        for content in upserts.values():
            check_article(content)
        result = await run_in_threadpool(
            knowledge.change_wiki,
            library_id,
            upserts=upserts,
            deletes=deletes,
            if_match=if_match(request),
        )
        return mutation_response(result)

    @app.get(LIBRARIES + "/wiki/{filename}", operation_id="readWikiArticle")
    async def read_wiki(library_id: UUID, filename: str, knowledge: Service):
        if not FILE_NAME.match(filename):
            invalid()
        content = await run_in_threadpool(knowledge.read_article, library_id, filename)
        return PlainTextResponse(content, media_type="text/markdown")

    @app.put(LIBRARIES + "/wiki/" + ARTICLE, include_in_schema=False, operation_id="replaceWikiArticle")
    async def replace_wiki(
        library_id: UUID, filename: str, request: Request, data: Article, knowledge: Service
    ):
        result = await run_in_threadpool(
            knowledge.change_wiki,
            library_id,
            upserts={filename: decode_article(data)},
            if_match=if_match(request),
        )
        return mutation_response(result)

    @app.delete(LIBRARIES + "/wiki/" + ARTICLE, include_in_schema=False, operation_id="removeWikiArticle")
    async def remove_wiki(library_id: UUID, filename: str, request: Request, knowledge: Service):
        result = await run_in_threadpool(
            knowledge.change_wiki,
            library_id,
            upserts={},  # required keyword: a removal is a change set that writes nothing
            deletes=[filename],
            if_match=if_match(request),
            is_delete=True,
        )
        return mutation_response(result)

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

    # -- LL #52 C1/C2: personal knowledge query (candidate contract, not served) --
    @app.post(LIBRARIES + "/query", include_in_schema=False, operation_id="personalQuery")
    async def personal_query(library_id: UUID, request: Request, knowledge: Service):
        values = await json_body(request, {"question"}, {"question"})
        question = values["question"]
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            invalid()
        return await run_in_threadpool(knowledge.personal_query, library_id, question.strip())
