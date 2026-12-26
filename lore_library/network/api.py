"""The general JSON API of knowledge networks and source admission.

The routes use the same ``NetworkService`` and the same runtime initialization as the knowledge
network pages, through ``lore_library.network.page_runtime``: no page cookie and no LightRAG
configuration is needed to create, list or read a network. Failures keep the public problem
format; the database error text and configuration stay out of responses.
"""

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from lore_library.files_api import json_body, problem_for
from lore_library.library_git import LibraryError
from lore_library.network.page_runtime import network_runtime
from lore_library.network.service import NetworkError
from lore_library.problems import Problem

COLLECTION = "/v1/networks"
ITEM = COLLECTION + "/{network_id}"
LIBRARIES = ITEM + "/libraries"
UNAVAILABLE_DETAIL = "knowledge network storage is not configured"


async def network_api_errors():
    """Keep the public network API's failure contract local to its routes."""
    try:
        yield
    except NetworkError as error:
        if error.reason == "source-not-current":
            raise Problem("invalid-source-state") from None
        if error.reason in {"invalid-input", "network-not-found"}:
            raise Problem(error.reason, detail=str(error)) from None
        raise Problem("persistence-unavailable") from None
    except psycopg.Error:
        raise Problem("persistence-unavailable") from None


networks_router = APIRouter(dependencies=[Depends(network_api_errors, scope="function")])


def runtime_of(request):
    runtime = network_runtime(request)
    if runtime is None:
        raise Problem("persistence-unavailable", detail=UNAVAILABLE_DETAIL)
    return runtime


@networks_router.get(COLLECTION, operation_id="listNetworks")
async def list_networks(request: Request):
    runtime = runtime_of(request)
    return {"items": await run_in_threadpool(runtime.service.list_networks)}


@networks_router.post(COLLECTION, status_code=201, operation_id="createNetwork")
async def create_network(request: Request):
    values = await json_body(request, {"name"}, {"name"})
    runtime = runtime_of(request)
    network = await run_in_threadpool(runtime.service.create_network, values["name"])
    return JSONResponse(network, status_code=201, headers={"Location": f"{COLLECTION}/{network['id']}"})


@networks_router.get(LIBRARIES, operation_id="listNetworkLibraries")
async def list_network_libraries(request: Request, network_id: str):
    runtime = runtime_of(request)
    return {"items": await run_in_threadpool(runtime.service.list_libraries, network_id)}


@networks_router.post(LIBRARIES, operation_id="selectNetworkLibrary")
async def select_network_library(request: Request, network_id: str):
    if request.query_params:
        raise Problem("invalid-input")
    values = await json_body(request, {"library_id"}, {"library_id"})
    library_id = values["library_id"]
    if not isinstance(library_id, str) or not library_id.strip():
        raise Problem("invalid-input")
    try:
        library_id.encode("utf-8")
    except UnicodeError:
        raise Problem("invalid-input") from None
    runtime = runtime_of(request)
    try:
        selection = await run_in_threadpool(runtime.service.select_library, network_id, library_id)
    except LibraryError as error:
        # Keep the files problem kind without exposing the library's on-disk location.
        raise Problem(problem_for(error).kind) from None
    return JSONResponse(
        {key: selection[key] for key in ("network_id", "library_id", "first")},
        background=runtime.selection_task(selection),
    )


@networks_router.get(ITEM, operation_id="getNetwork")
async def get_network(request: Request, network_id: str):
    runtime = runtime_of(request)
    return await run_in_threadpool(runtime.service.get_network, network_id)


@networks_router.get(ITEM + "/pending", operation_id="listNetworkPending")
async def list_network_pending(request: Request, network_id: str):
    network = runtime_of(request).service
    return {"items": await run_in_threadpool(network.pending_items, network_id)}


@networks_router.get(
    "/v1/libraries/{library_id}/sources/{source_id}/admission", operation_id="getSourceAdmission"
)
async def get_source_admission(request: Request, library_id: str, source_id: str):
    network = runtime_of(request).service
    return await run_in_threadpool(network.source_admission, library_id, source_id)
