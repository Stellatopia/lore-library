"""Model runtime API: the loopback surface behind the OpenCode plugin tools.

Mounted at /runtime on the same loopback service. Every request carries the token of one active
model run, which binds it to a single library and mode. With no active run every call is refused.
A tool is admitted only in the modes whose closed allowlist offers it (knowledge.agent_contract):
reading a committed Wiki passage is a personal_query tool and writing a draft a generate tool, so
one address serves each in its own mode and a Wiki write is refused outside generation. Refusals
are exact: 401 for a missing, unknown or expired token, 403 for a live token used outside its
mode, 422 for a body or parameter that is not what the tool takes. Internal errors never carry
details.
"""

import json
import logging
import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.concurrency import run_in_threadpool

from lore_library.knowledge.agent_contract import modes_offering
from lore_library.problems import Problem

LOGGER = logging.getLogger(__name__)
FILE_NAME = re.compile(r"^[0-9]{2}-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
GENERATE = "generate"
ASK = "ask"
LINE = re.compile(r"[1-9][0-9]{0,8}")  # a 1-based line number, short enough to be one
PASSAGE_PARAMETERS = {"start_line", "end_line"}


def refuse(status):
    return JSONResponse({"detail": f"runtime request refused ({status})"}, status_code=status)


def line_parameter(request, name):
    values = request.query_params.getlist(name)
    if len(values) != 1 or not LINE.fullmatch(values[0]):
        raise Problem("invalid-input")
    return int(values[0])


def build_runtime_app(get_service):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def register(method, path, tool, handler, *, body=True):
        modes = modes_offering(tool)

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
            if session.mode not in modes:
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

    def list_wiki(service, session, request, values):
        return service.tool_list_wiki(session)

    def read_wiki(service, session, request, values):
        filename = request.path_params["filename"]
        if not FILE_NAME.fullmatch(filename):
            raise Problem("invalid-input")
        if session.mode == GENERATE:  # a draft of the generation in progress, as stored now
            return PlainTextResponse(service.tool_read_wiki(session, filename))
        if set(request.query_params) - PASSAGE_PARAMETERS:
            raise Problem("invalid-input")  # a committed passage: start_line and end_line, nothing else
        start = line_parameter(request, "start_line")
        end = line_parameter(request, "end_line")
        return service.tool_read_wiki_passage(session, filename, start, end)

    def search(service, session, request, values):
        return service.tool_search(session, values)

    def resolve(service, session, request, values):
        if not isinstance(values.get("source_ref"), dict):
            raise Problem("invalid-input")
        return service.tool_resolve(session, values["source_ref"])

    register("GET", "/inputs", "list_inputs", inputs, body=False)
    register("POST", "/inputs/read", "read_input", read_input)
    register("POST", "/plan", "write_plan", plan)
    register("POST", "/wiki", "write_wiki", write_wiki)
    register("GET", "/wiki", "list_wiki", list_wiki, body=False)
    register("GET", "/wiki/{filename}", "read_wiki", read_wiki, body=False)
    register("POST", "/search", "search", search)
    register("POST", "/resolve", "read_source", resolve)

    @app.exception_handler(Exception)
    async def internal(request, exc):
        LOGGER.error("Unexpected runtime tool failure", exc_info=True)
        return JSONResponse({"detail": "runtime request failed"}, status_code=500)

    return app
