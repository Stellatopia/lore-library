"""Loopback HTTP interface for library management and the knowledge pipeline."""

import json
import logging
import re
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from lore_library import knowledge_api
from lore_library.config import Settings, connect_database
from lore_library.knowledge import runtime as knowledge_runtime
from lore_library.knowledge.service import KnowledgeService
from lore_library.knowledge.toolapi import build_runtime_app
from lore_library.problems import Problem
from lore_library.repository import Repository

CONTRACTS = sorted(
    (Path(__file__).resolve().parents[1] / "specs/contracts").glob("*.openapi.json"),
    key=lambda path: path.name != "library-management.openapi.json",
)

COLLECTION = "/v1/libraries"
ITEM = COLLECTION + "/{library_id}"
LOGGER = logging.getLogger(__name__)


def invalid():
    return Problem("invalid-input")


def reject_constant(value):
    raise ValueError("Non-JSON constant")


async def metadata_body(request: Request):
    media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media not in ("", "application/json"):
        raise invalid()
    raw = await request.body()
    if not raw and not media:
        raise invalid()
    try:
        values = json.loads(raw.decode("utf-8"), parse_constant=reject_constant)
    except ValueError:
        raise Problem("malformed-json") from None
    if not isinstance(values, dict) or not values or set(values) - {"name", "description"}:
        raise invalid()
    if request.method == "POST" and "name" not in values:
        raise invalid()
    if "name" in values:
        name = values["name"]
        if not isinstance(name, str):
            raise invalid()
        name = name.strip()
        if not 1 <= len(name) <= 120 or "\0" in name:
            raise invalid()
        values["name"] = name
    description = values.get("description")
    if description is not None and (
        not isinstance(description, str) or len(description) > 2000 or "\0" in description
    ):
        raise invalid()
    try:
        for value in values.values():
            if isinstance(value, str):
                value.encode("utf-8")
    except UnicodeError:
        raise invalid() from None
    return values


Metadata = Annotated[dict, Depends(metadata_body)]


def parse_id(library_id):
    try:
        return UUID(library_id)
    except ValueError:
        raise invalid() from None


def precondition(request):
    values = request.headers.getlist("if-match")
    if not values:
        raise Problem("missing-precondition")
    if len(values) != 1 or not re.fullmatch(r'"[1-9][0-9]*"', values[0]):
        raise invalid()
    return values[0]


def integer_parameter(request, name, default, minimum, maximum):
    raw = request.query_params.get(name, str(default))
    if not re.fullmatch(r"[0-9]+", raw):
        raise invalid()
    try:
        value = int(raw)
    except ValueError:
        raise invalid() from None
    if not minimum <= value <= maximum:
        raise invalid()
    return value


def library_response(body, *, created=False):
    headers = {"ETag": f'"{body["revision"]}"'}
    if created:
        headers["Location"] = f"{COLLECTION}/{body['id']}"
    return JSONResponse(body, status_code=201 if created else 200, headers=headers)


def served_contract():
    """The served OpenAPI document: the library contract plus each additive capability contract."""
    primary = json.loads(CONTRACTS[0].read_text(encoding="utf-8"))  # the accepted F17 contract
    for path in CONTRACTS[1:]:
        document = json.loads(path.read_text(encoding="utf-8"))
        assert not set(document["paths"]) & set(primary["paths"]), path  # capabilities never overlap
        primary["paths"].update(document["paths"])
        for kind, items in document.get("components", {}).items():
            for name, schema in items.items():
                current = primary["components"].setdefault(kind, {}).setdefault(name, schema)
                assert current == schema, f"component {kind}/{name} differs in {path.name}"
    return primary


def create_app(*, connect=None, knowledge=None):
    """`knowledge`: None reads the runtime settings from the environment, False disables them."""

    @asynccontextmanager
    async def lifespan(app):
        settings = Settings.from_env()
        repo = Repository(connect if connect is not None else lambda: connect_database(settings.database_url))
        repo.check_ready()
        app.state.repository = repo
        app.state.store = settings.source_root
        app.state.knowledge = KnowledgeService(
            repo,
            None if knowledge is False else knowledge or knowledge_runtime.RuntimeSettings.from_env(),
            settings.source_root,
        )
        yield

    contract = served_contract()

    app = FastAPI(
        title=contract["info"]["title"],
        version=contract["info"]["version"],
        lifespan=lifespan,
        redoc_url=None,
        redirect_slashes=False,
    )

    @app.exception_handler(Problem)
    async def public_problem(request, exc):
        return exc.response()

    @app.exception_handler(RequestValidationError)
    async def validation_problem(request, exc):
        return invalid().response()

    @app.middleware("http")
    async def internal_problem(request, call_next):
        try:
            response = await call_next(request)
            if request.url.path.startswith(COLLECTION + "/"):
                response.headers["Cache-Control"] = "no-store"
            return response
        except Exception:
            LOGGER.error("Unexpected internal failure", exc_info=True)
            return Problem("internal-error").response()

    @app.post(COLLECTION, status_code=201, operation_id="createLibrary")
    def create_library(request: Request, values: Metadata):
        return library_response(request.app.state.repository.create(values), created=True)

    @app.get(COLLECTION, operation_id="listLibraries")
    def list_libraries(request: Request):
        status = request.query_params.get("status", "active")
        if status not in ("active", "archived", "all"):
            raise invalid()
        limit = integer_parameter(request, "limit", 50, 1, 100)
        offset = integer_parameter(request, "offset", 0, 0, 2147483647)
        return request.app.state.repository.list(status, limit, offset)

    @app.get(ITEM, operation_id="getLibrary")
    def get_library(request: Request, library_id: str):
        return library_response(request.app.state.repository.get(parse_id(library_id)))

    @app.patch(ITEM, operation_id="updateLibrary")
    def update_library(request: Request, library_id: str, values: Metadata):
        body = request.app.state.repository.change(parse_id(library_id), precondition(request), values=values)
        return library_response(body)

    @app.post(ITEM + "/archive", operation_id="archiveLibrary")
    def archive_library(request: Request, library_id: str):
        body = request.app.state.repository.change(
            parse_id(library_id), precondition(request), target="archived"
        )
        return library_response(body)

    @app.post(ITEM + "/restore", operation_id="restoreLibrary")
    def restore_library(request: Request, library_id: str):
        body = request.app.state.repository.change(
            parse_id(library_id), precondition(request), target="active"
        )
        return library_response(body)

    # This is a contract-first API. Check the actual registered operations before
    # publishing the approved contract, including their method, path and operation ID.
    # Sources, wiki, index, search, resolution and answers are additive capability contracts.
    knowledge_api.register(
        app,
        repository=lambda: app.state.repository,
        knowledge=lambda: app.state.knowledge,
        store=lambda: app.state.store,
    )
    app.mount("/runtime", build_runtime_app(lambda: app.state.knowledge))
    declared = {
        (method.upper(), path, operation["operationId"])
        for path, item in contract["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and "operationId" in operation
    }
    registered = {
        (method, route.path, route.operation_id)
        for route in app.routes
        if getattr(route, "include_in_schema", False)
        for method in route.methods
    }
    if registered != declared:
        raise ValueError("Registered operations differ from the API contract")

    def openapi():
        return deepcopy(contract)

    app.openapi = openapi
    return app
