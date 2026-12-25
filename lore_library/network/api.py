"""The general JSON API of knowledge networks (issue #503).

The routes use the same ``NetworkService`` and the same runtime initialization as the knowledge
network pages, through ``lore_library.network.page_runtime``: no page cookie and no LightRAG
configuration is needed to create, list or read a network. Failures keep the public problem
format; the database error text and configuration stay out of responses.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from lore_library.files_api import json_body
from lore_library.network.page_runtime import network_runtime
from lore_library.problems import Problem

COLLECTION = "/v1/networks"
ITEM = COLLECTION + "/{network_id}"
UNAVAILABLE_DETAIL = "knowledge network storage is not configured"
KINDS = {"invalid-input": "invalid-input", "network-not-found": "network-not-found"}

networks_router = APIRouter()


async def network_problem(request, error):
    """The public problem for a ``NetworkError`` the three network routes may raise."""
    kind = KINDS.get(error.reason)
    if kind is None:
        return Problem("persistence-unavailable").response()
    return Problem(kind, detail=str(error)).response()


async def database_problem(request, error):
    return Problem("persistence-unavailable").response()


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


@networks_router.get(ITEM, operation_id="getNetwork")
async def get_network(request: Request, network_id: str):
    runtime = runtime_of(request)
    return await run_in_threadpool(runtime.service.get_network, network_id)
