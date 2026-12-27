"""The general JSON API of knowledge networks and source admission.

The routes use the same ``NetworkService`` and the same runtime initialization as the knowledge
network pages, through ``lore_library.network.page_runtime``: no page cookie and no LightRAG
configuration is needed to create, list or read a network. Failures keep the public problem
format; the database error text and configuration stay out of responses.
"""

from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from lore_library.files_api import json_body, problem_for
from lore_library.library_disk import LibraryError
from lore_library.network.page_runtime import network_runtime
from lore_library.network.service import NetworkError
from lore_library.network.wiki_review import batch_preview, decide_batch, pending_batches
from lore_library.problems import Problem

COLLECTION = "/v1/networks"
ITEM = COLLECTION + "/{network_id}"
LIBRARIES = ITEM + "/libraries"
APPROVE = ITEM + "/approve"
REJECT = ITEM + "/reject"
UNAVAILABLE_DETAIL = "knowledge network storage is not configured"

# Refusals of the single-network vote: a mapping or membership that is not there is a
# missing source; the other states mean this exact version can no longer be confirmed.
APPROVAL_NOT_FOUND = {"mapping-not-found", "library-not-selected"}
APPROVAL_REFUSED = {
    "source-approved",
    "source-rejected",
    "version-changed",
    "source-moved",
    "source-changed",
    "source-registration-pending",
}


async def network_api_errors():
    """Keep the public network API's failure contract local to its routes."""
    try:
        yield
    except NetworkError as error:
        if error.reason == "source-not-current" or error.reason in APPROVAL_REFUSED:
            raise Problem("invalid-source-state") from None
        if error.reason in APPROVAL_NOT_FOUND:
            raise Problem("source-not-found") from None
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
    kind = request.query_params.get("type", "source")
    if kind == "wiki":
        return {
            "items": await run_in_threadpool(
                pending_batches, network, request.app.state.runtime_dir, network_id
            )
        }
    if kind != "source":
        raise Problem("invalid-input")
    return {"items": await run_in_threadpool(network.pending_items, network_id)}


@networks_router.get(
    LIBRARIES + "/{library_id}/wiki-changes/{change_id}", operation_id="getNetworkWikiPreview"
)
async def get_network_wiki_preview(
    request: Request, network_id: str, library_id: str, change_id: str, path: str | None = None
):
    network = runtime_of(request).service
    preview = await run_in_threadpool(
        batch_preview, network, request.app.state.runtime_dir, network_id, library_id, change_id, path
    )
    if preview is None:
        raise Problem("wiki-not-found")
    return preview


async def decision_body(request, *, reject=False):
    if request.query_params:
        raise Problem("invalid-input")
    shared = {"library_id", "version"}
    if reject:
        shared.add("reason")
    source = shared | {"source_id"}
    wiki = shared | {"type", "change_id", "selected_at"}
    values = await json_body(request, source | wiki, shared)
    if set(values) == source:
        return values
    if set(values) != wiki or values["type"] != "wiki":
        raise Problem("invalid-input")
    # In particular, a missing selection must never bind a delayed vote to a new membership.
    for value in values.values():
        if not isinstance(value, str) or not value.strip():
            raise Problem("invalid-input")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise Problem("invalid-input") from None
    try:
        UUID(values["change_id"])
        UUID(values["version"])
    except ValueError:
        raise Problem("invalid-input") from None
    if values["change_id"] != values["version"]:
        raise Problem("invalid-wiki-state")
    return values


async def wiki_decision(request, runtime, network_id, values):
    try:
        return await run_in_threadpool(
            decide_batch, runtime, request.app.state.runtime_dir, network_id, values
        )
    except NetworkError as error:
        if error.reason == "library-not-selected":
            raise Problem("wiki-not-found") from None
        if error.reason in {
            "version-changed",
            "already-approved",
            "wiki-rejected",
            "wiki-published",
            "wiki-votes-pending",
        }:
            raise Problem("invalid-wiki-state") from None
        if error.reason == "commit-outcome-unknown":
            raise Problem(error.reason) from None
        raise
    except LibraryError as error:
        raise Problem(problem_for(error).kind) from None


@networks_router.post(APPROVE, operation_id="approveNetworkSource")
async def approve_network_source(request: Request, network_id: str):
    """Approve the requested original or the explicit whole Wiki batch for this network."""
    values = await decision_body(request)
    runtime = runtime_of(request)
    if "change_id" in values:
        return await wiki_decision(request, runtime, network_id, values)
    result = await run_in_threadpool(
        runtime.service.approve_with_result,
        network_id,
        values["library_id"],
        values["source_id"],
        values["version"],
    )
    # The progress report is part of the vote's own transaction: a failure there rolls the
    # vote back, so a retry records it once, and the committed vote always answers.
    background = BackgroundTask(runtime.update_activated, result) if result["activated_network_ids"] else None
    return JSONResponse({**result["progress"], "status": result["mapping"]["status"]}, background=background)


@networks_router.post(REJECT, operation_id="rejectNetworkSource")
async def reject_network_source(request: Request, network_id: str):
    """Reject the requested original or whole Wiki batch, keeping the first reason."""
    values = await decision_body(request, reject=True)
    runtime = runtime_of(request)
    if "change_id" in values:
        return await wiki_decision(request, runtime, network_id, values)
    return await run_in_threadpool(
        runtime.service.reject,
        network_id,
        values["library_id"],
        values["source_id"],
        values["version"],
        values["reason"],
    )


@networks_router.get(
    "/v1/libraries/{library_id}/sources/{source_id}/admission", operation_id="getSourceAdmission"
)
async def get_source_admission(request: Request, library_id: str, source_id: str):
    network = runtime_of(request).service
    return await run_in_threadpool(network.source_admission, library_id, source_id)


def _source_index_status(runtime, report, library_id, source_id):
    network_id = report["network_id"]
    mapping = runtime.service.locate(network_id, library_id, source_id=source_id)
    if mapping is None:
        raise Problem("source-not-found")
    try:
        library = runtime.service.libraries.get(library_id)
        with library.locked():
            record, _, _ = library.record_and_bytes(source_id)
            version = library.source_versions().get(record["path"], library.revision())
            state = mapping["status"]
            if (
                record["status"] != "current"
                or version != mapping["version"]
                or record["path"] != mapping["path"]
                or record["content_sha256"] != mapping["content_sha256"]
            ):
                state = "not_current"
            elif state == "approved":
                approval = runtime.service.source_approval(library_id, source_id, version)
                vote = {**mapping, "released": network_id in approval["network_ids"]}
                state = runtime.update_states([vote], report)[(library_id, source_id)]
    except LibraryError as error:
        if error.reason in ("source-not-found", "library-not-found", "library-archived"):
            raise Problem("source-not-found") from None
        raise Problem("storage-failure") from None
    return {
        "library_id": library_id,
        "source_id": source_id,
        "version": version,
        "state": state,
        "available": state == "indexed",
    }


@networks_router.get(ITEM + "/index", operation_id="getNetworkIndex")
def get_network_index(
    request: Request, network_id: str, library_id: str | None = None, source_id: str | None = None
):
    if (library_id is None) != (source_id is None) or any(
        value is not None and (not value.strip() or "\0" in value) for value in (library_id, source_id)
    ):
        raise Problem(
            "invalid-input", detail="library_id and source_id must be supplied together as nonempty IDs"
        )
    runtime = runtime_of(request)
    if runtime.index is None:
        runtime.service.get_network(network_id)
        raise Problem("runtime-unavailable", detail="knowledge network index is not configured")
    report = runtime.index.status(network_id)
    build = report["latest_build"]
    response = {
        "network_id": report["network_id"],
        "state": report["state"],
        "available": report["state"] == "ready",
        "generation": report["generation"],
        "build_status": build["status"] if build else None,
    }
    if library_id is not None:
        response["source"] = _source_index_status(runtime, report, library_id, source_id)
    return response
