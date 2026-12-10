"""Model runtime API: the loopback surface behind the OpenCode plugin tools.

Mounted at /runtime on the same loopback service. Every request carries the token of one active
model run, which binds it to a single library and mode. With no active run every call is refused.
Refusals are exact: 401 for a missing, unknown or expired token, 403 for a live token used outside
its mode, 422 for a body that is not a JSON object. Internal errors never carry details.
"""

import json
import logging
import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from lore_library.problems import Problem

LOGGER = logging.getLogger(__name__)
FILE_NAME = re.compile(r"^[0-9]{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
GENERATE = "generate"
ASK = "ask"


def refuse(status):
    return JSONResponse({"detail": f"runtime request refused ({status})"}, status_code=status)


def build_runtime_app(get_service, public=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def register(method, path, mode, handler, *, body=True):
        async def endpoint(request: Request):
            service = get_service()
            authorization = request.headers.get("authorization", "")
            session = (
                service.sessions.get(authorization.removeprefix("Bearer "))
                if authorization.startswith("Bearer ")
                else None
            )
            if session is None:
                return refuse(401)
            if session.mode != mode:
                return refuse(403)
            values = None
            if body:
                try:
                    values = json.loads((await request.body()).decode("utf-8"))
                except ValueError:
                    return refuse(422)
                if not isinstance(values, dict):
                    return refuse(422)
            try:
                return await run_in_threadpool(handler, service, session, request, values)
            except Problem as exc:
                return (
                    refuse(422)
                    if exc.kind == "invalid-input"
                    else JSONResponse({"detail": exc.kind}, status_code=exc.status)
                )

        app.add_api_route(path, endpoint, methods=[method], include_in_schema=False)

    def inputs(service, session, request, values):
        return service.tool_list_inputs(session)

    def read_input(service, session, request, values):
        return service.tool_read_input(session, values)

    def plan(service, session, request, values):
        return service.tool_write_plan(session, values.get("plan"))

    def write_wiki(service, session, request, values):
        return service.tool_write_wiki(session, values.get("filename"), values.get("content"))

    def read_wiki(service, session, request, values):
        filename = request.path_params["filename"]
        if not FILE_NAME.match(filename):
            raise Problem("invalid-input")
        return PlainTextResponse(service.tool_read_wiki(session, filename))

    def search(service, session, request, values):
        return service.tool_search(session, values)

    def resolve(service, session, request, values):
        if not isinstance(values.get("source_ref"), dict):
            raise Problem("invalid-input")
        return service.tool_resolve(session, values["source_ref"])

    register("GET", "/inputs", GENERATE, inputs, body=False)
    register("POST", "/inputs/read", GENERATE, read_input)
    register("POST", "/plan", GENERATE, plan)
    register("POST", "/wiki", GENERATE, write_wiki)
    register("GET", "/wiki/{filename}", GENERATE, read_wiki, body=False)
    register("POST", "/search", ASK, search)
    register("POST", "/resolve", ASK, resolve)

    if public is not None:
        # The service's public API is reachable below the same loopback prefix the model is told; it
        # takes no run token and keeps its own contract and checks.
        app.mount("/", public)

    @app.exception_handler(Exception)
    async def internal(request, exc):
        LOGGER.error("Unexpected runtime tool failure", exc_info=True)
        return JSONResponse({"detail": "runtime request failed"}, status_code=500)

    return app
