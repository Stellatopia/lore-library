"""The contract of the ``files`` storage, as ``tests/test_t10_contract.py`` checks the one of
``postgres``: the files below ``specs/contracts/files/`` are valid OpenAPI 3.1, their examples
conform, and the service registers exactly the operations they declare.

The contracts of ``postgres`` are not read here and the service under ``files`` does not read
them either: the two storages have separate contracts.
"""

import json
import pathlib
from copy import deepcopy

import jsonschema
import pytest
from fastapi import APIRouter
from openapi_spec_validator import validate as validate_spec

from files.files_tools import (
    files_client,  # noqa: F401 - the fixture, imported for pytest
    library_root,
    runtime_dir,
    service,
)
from lore_library import contracts
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.files_api import served_contract
from lore_library.knowledge.llm import ModelError
from lore_library.network.page_runtime import NetworkRuntime
from lore_library.wiki_candidates import WikiCandidates

CONTRACTS = pathlib.Path(__file__).resolve().parents[2] / "specs/contracts/files"
DOCUMENTS = [
    json.loads(path.read_text(encoding="utf-8")) for path in sorted(CONTRACTS.glob("*.openapi.json"))
]
METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
assert DOCUMENTS, f"no contract below {CONTRACTS}"


def merged():
    """What the files come to once put together, counted here and not by the service."""
    document = deepcopy(DOCUMENTS[0])
    for capability in DOCUMENTS[1:]:
        document["paths"].update(capability["paths"])
        for kind, items in capability.get("components", {}).items():
            document["components"].setdefault(kind, {}).update(items)
    return document


MERGED = merged()


def deref(schema):
    """Inline local ``$ref`` links so a schema can be validated on its own."""
    if isinstance(schema, dict):
        if set(schema) == {"$ref"}:
            node = MERGED
            for segment in schema["$ref"][2:].split("/"):
                node = node[segment]
            return deref(node)
        return {key: deref(value) for key, value in schema.items()}
    if isinstance(schema, list):
        return [deref(item) for item in schema]
    return schema


def examples(media):
    if "example" in media:
        yield media["example"]
    for example in media.get("examples", {}).values():
        yield example["value"]


def test_contracts_are_valid_openapi_31_with_conforming_examples():
    for document in DOCUMENTS:
        assert document["openapi"] == "3.1.0"
        validate_spec(document)
    validate_spec(MERGED)
    count = operations = 0
    for item in MERGED["paths"].values():
        for method, operation in item.items():
            if method not in METHODS:
                continue
            operations += 1
            for content in operation.get("requestBody", {}).get("content", {}).values():
                for example in examples(content):
                    jsonschema.validate(example, deref(content["schema"]))
                    count += 1
            for response in operation["responses"].values():
                for content in response.get("content", {}).values():
                    for example in examples(content):
                        jsonschema.validate(example, deref(content["schema"]))
                        count += 1
                for header in response.get("headers", {}).values():
                    if "example" in header:
                        jsonschema.validate(header["example"], deref(header["schema"]))
                        count += 1
    # Validate every declared example, not a fixed example count. The frame declares no operation
    # yet: LL-L2d-1b and LL-L2d-1c add them, and from the first one on an example is required.
    assert count > 0 or operations == 0


def test_the_service_serves_the_merged_contracts_and_exactly_their_operations(files_client):
    served = files_client.get("/openapi.json")
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("application/json")
    assert served.json() == MERGED
    assert served.json() == create_app(storage=FILES).openapi() == served_contract()
    assert set(served.json()["paths"]) == {path for document in DOCUMENTS for path in document["paths"]}
    assert contracts.registered(files_client.app) == contracts.declared(MERGED)


def test_an_operation_the_contract_does_not_declare_is_refused(tmp_path):
    root = library_root(tmp_path)
    root.mkdir()
    app = create_app(storage=FILES, library_root=root, runtime_dir=runtime_dir(tmp_path))
    undeclared = APIRouter()

    @undeclared.get("/nowhere/{library_id}", operation_id="nowhere")
    def nowhere(library_id: str):
        return {"library_id": library_id}

    app.include_router(undeclared)  # as a capability hangs its router, one line in files_api
    assert contracts.registered(app) == contracts.declared(MERGED) | {
        ("GET", "/nowhere/{library_id}", "nowhere")
    }
    with pytest.raises(ValueError, match="Registered operations differ from the API contract"):
        contracts.assert_registered(app, app.openapi())


# -- every operation answers the structure its contract declares -------------------------------


class QueueQmd:
    """The QMD of one conformance run: registered collections and no hits."""

    def __init__(self):
        self.registered = {}

    def __call__(self, *args):
        if args[:2] == ("collection", "show"):
            if args[2] in self.registered:
                return 0, f"collection {args[2]}\n  Path: {self.registered[args[2]]}\n"
            return 1, "no such collection"
        if args[:2] == ("collection", "add"):
            self.registered[args[4]] = args[2]
            return 0, ""
        if args[:2] == ("collection", "remove"):
            self.registered.pop(args[2], None)
            return 0, ""
        if args[0] == "search":
            return 0, "[]"
        return 0, ""


class FailingModel:
    """A model that answers no call; a compile reports the failure and writes its record."""

    def complete(self, request):
        raise ModelError("runtime-unavailable", "no model for the contract test")


def response_schema(operation, status):
    content = operation["responses"][str(status)]["content"]
    assert "application/json" in content, (operation["operationId"], status, list(content))
    return deref(content["application/json"]["schema"])


def matching_branch(schema, body):
    if "oneOf" not in schema:
        return schema
    for branch in schema["oneOf"]:
        try:
            jsonschema.validate(body, branch)
        except jsonschema.ValidationError:
            continue
        return branch
    raise AssertionError(f"a response matches no branch of {list(schema['oneOf'])}: {body}")


def test_every_operation_answers_the_fields_its_contract_declares(tmp_path, monkeypatch):
    """Drive every declared operation through the service once, then hold each answer to its
    contract: the required fields the schema generates are all in the body, no undeclared field is
    there when the schema forbids it, and the body validates against the schema."""
    seen = {}
    with service(monkeypatch, tmp_path, qmd=QueueQmd(), model=FailingModel()) as client:

        def call(operation_id, method, path, **options):
            response = client.request(method, path, **options)
            assert response.status_code in (200, 201), (operation_id, response.status_code, response.text)
            assert response.headers["content-type"].startswith("application/json"), (
                operation_id,
                response.headers.get("content-type"),
            )
            seen[operation_id] = (response.status_code, response.json())
            return response.json()

        library = call("createLibrary", "POST", "/v1/libraries", json={"name": "attendance"})
        library_id = library["id"]
        call("listLibraries", "GET", "/v1/libraries")

        # The files service fixture forbids PostgreSQL connections; the real network storage is
        # exercised in tests/network/test_api.py, and this holds the network answers to their schema.
        class Networks:
            libraries = client.app.state.libraries

            network = {
                "id": "95c4f9df-1fbe-49d9-8275-f330287cc956",
                "name": "attendance",
                "created_at": "2026-12-22T01:02:03.000000Z",
            }

            def create_network(self, name):
                return dict(self.network)

            def list_networks(self):
                return [dict(self.network)]

            def pending_items(self, network_id):
                return []

            def wiki_vote_progress(self, library_id, change_id, *, runtime_dir):
                member = self.network["id"]
                return {
                    "selected_at": {member: self.network["created_at"]},
                    "status": "pending",
                    "waiting": [member],
                    "approved": [],
                    "rejected_by": None,
                    "reason": None,
                }

            def source_admission(self, library_id, source_id):
                return {
                    "library_id": library_id,
                    "source_id": source_id,
                    "version": 1,
                    "decision": "not_required",
                    "networks": [],
                    "pending_network_ids": [],
                    "rejection": None,
                }

            def approve_with_result(self, network_id, library_id, source_id, version):
                return {
                    "mapping": {"status": "approved"},
                    "effective": False,
                    "activated_network_ids": [],
                    "progress": self.source_admission(library_id, source_id),
                }

            def reject(self, network_id, library_id, source_id, version, reason):
                return {
                    "library_id": library_id,
                    "source_id": source_id,
                    "version": version,
                    "network_id": self.network["id"],
                    "reason": reason,
                    "decided_at": "2026-12-22T01:02:03.000000Z",
                }

            def select_library(self, network_id, library_id):
                return {"network_id": network_id, "library_id": library_id, "first": True, "added": []}

            def list_libraries(self, network_id):
                return [
                    {
                        "network_id": network_id,
                        "library_id": library_id,
                        "selected_at": self.network["created_at"],
                        "is_default": False,
                    }
                ]

            def get_network(self, network_id):
                return dict(self.network)

        class Index:
            def status(self, network_id):
                return {"network_id": network_id, "state": "paused", "generation": None, "latest_build": None}

        with monkeypatch.context() as network_context:
            network_context.setattr(
                client.app.state, "network", NetworkRuntime(Networks(), Index()), raising=False
            )
            network = call("createNetwork", "POST", "/v1/networks", json={"name": "attendance"})
            call("listNetworks", "GET", "/v1/networks")
            memberships = f"/v1/networks/{network['id']}/libraries"
            call("selectNetworkLibrary", "POST", memberships, json={"library_id": library_id})
            call("listNetworkLibraries", "GET", memberships)
            call("getNetwork", "GET", f"/v1/networks/{network['id']}")
            call("getNetworkIndex", "GET", f"/v1/networks/{network['id']}/index")
            call("listNetworkPending", "GET", f"/v1/networks/{network['id']}/pending")
            store = WikiCandidates(client.app.state.runtime_dir, client.app.state.libraries.get(library_id))
            batch = store.register({"wiki/topics/example.md": b"---\ntitle: Example\n---\nCandidate"}, {})
            call(
                "getNetworkWikiPreview",
                "GET",
                f"{memberships}/{library_id}/wiki-changes/{batch['change_id']}",
            )

            call(
                "approveNetworkSource",
                "POST",
                f"/v1/networks/{network['id']}/approve",
                json={"library_id": library_id, "source_id": "example", "version": 1},
            )
            call(
                "rejectNetworkSource",
                "POST",
                f"/v1/networks/{network['id']}/reject",
                json={"library_id": library_id, "source_id": "example", "version": 1, "reason": "不相关"},
            )
            call("getSourceAdmission", "GET", f"/v1/libraries/{library_id}/sources/example/admission")
        from test_library_hub_adopt import wiki  # noqa: PLC0415 - the llm-wiki layout helper

        wiki(client.app.state.hub.path, "adopted")
        adopted = call("adoptLibrary", "POST", "/v1/libraries/adopt", json={"name": "adopted"})
        call("getLibrary", "GET", f"/v1/libraries/{library_id}")
        call(
            "updateLibrary",
            "PATCH",
            f"/v1/libraries/{library_id}",
            json={"title": "考勤制度"},
            headers={"If-Match": f'"{library["revision"]}"'},
        )
        archived = call(
            "archiveLibrary",
            "POST",
            f"/v1/libraries/{adopted['id']}/archive",
            headers={"If-Match": f'"{adopted["revision"]}"'},
        )
        call(
            "restoreLibrary",
            "POST",
            f"/v1/libraries/{adopted['id']}/restore",
            headers={"If-Match": f'"{archived["revision"]}"'},
        )

        quote = "全职员工每个工作日工作八小时。"
        source = call(
            "createSource",
            "POST",
            f"/v1/libraries/{library_id}/sources",
            params={"filename": "rules.md"},
            content=(quote + "\n每周工作五天。\n").encode("utf-8"),
            headers={"Content-Type": "application/octet-stream"},
        )
        call("listSources", "GET", f"/v1/libraries/{library_id}/sources")
        call("getSource", "GET", f"/v1/libraries/{library_id}/sources/{source['id']}")
        call(
            "readSourceContent",
            "GET",
            f"/v1/libraries/{library_id}/sources/{source['id']}/content",
            params={"start_line": 1, "end_line": 1},
        )
        call(
            "resolveSource",
            "POST",
            f"/v1/libraries/{library_id}/sources/resolve",
            json={
                "source_ref": {"source_id": source["id"], "start_line": 1, "end_line": 1},
                "quote": quote,
            },
        )
        call(
            "verifyCitation",
            "POST",
            f"/v1/libraries/{library_id}/citations/verify",
            json={"path": source["path"], "start_line": 1, "end_line": 1, "quote": quote},
        )

        article = (
            "---\n"
            'title: "考勤制度"\n'
            'category: "reference"\n'
            f'sources: ["{source["path"]}"]\n'
            'updated: "2026-12-20"\n'
            "---\n\n"
            "# 考勤制度\n\n"
            f"{quote}[^k1]\n\n"
            f'[^k1]: "{quote}" — [考勤制度](<{source["path"]}#L1>)\n'
        )
        client.app.state.libraries.get(library_id).apply(
            {"wiki/references/attendance.md": article.encode("utf-8")}, "compile", "write attendance"
        )
        call("listWikiArticles", "GET", f"/v1/libraries/{library_id}/wiki")
        call("getWikiBacklog", "GET", f"/v1/libraries/{library_id}/wiki/backlog")
        call("getWikiArticle", "GET", f"/v1/libraries/{library_id}/wiki/attendance.md")
        call("listRelations", "GET", f"/v1/libraries/{library_id}/relations")

        call("getLibraryIndex", "GET", f"/v1/libraries/{library_id}/index")
        call("refreshLibraryIndex", "POST", f"/v1/libraries/{library_id}/index")
        call("searchLibrary", "POST", f"/v1/libraries/{library_id}/search", json={"query": "年假"})
        call("searchLibraries", "POST", "/v1/search", json={"query": "年假"})
        call("askLibrary", "POST", f"/v1/libraries/{library_id}/ask", json={"question": "年假有几天？"})
        call("askLibraries", "POST", "/v1/ask", json={"question": "年假有几天？"})
        report = call("generateWiki", "POST", f"/v1/libraries/{library_id}/wiki/generate", json={})
        call("getRun", "GET", f"/v1/runs/{report['run_id']}")

        source_place = f"/v1/libraries/{library_id}/sources/{source['id']}"
        call("expireSource", "POST", source_place + "/expire", json={"reason": "换版"})
        call("reinstateSource", "POST", source_place + "/reinstate", json={})
        call(
            "updateSourceValidity",
            "PATCH",
            source_place,
            json={"valid_from": "2026-02-01", "reason": "新有效期"},
        )
        call("removeSource", "POST", source_place + "/remove", json={})
        history = call(
            "listHistory", "GET", f"/v1/libraries/{library_id}/history", params={"path": source["path"]}
        )
        call(
            "readHistoryRevision",
            "GET",
            f"/v1/libraries/{library_id}/history/{history['commits'][-1]['revision']}",
            params={"path": source["path"]},
        )

    operations = {
        operation["operationId"]: operation
        for item in MERGED["paths"].values()
        for method, operation in item.items()
        if method in METHODS and isinstance(operation, dict) and "operationId" in operation
    }
    assert set(seen) == set(operations), sorted(set(operations) - set(seen))
    for operation_id, (status, body) in seen.items():
        schema = response_schema(operations[operation_id], status)
        branch = matching_branch(schema, body)
        expected = set(branch.get("required", []))
        assert expected <= set(body), (operation_id, "missing", sorted(expected - set(body)))
        if branch.get("additionalProperties") is False:
            extra = set(body) - set(branch.get("properties", {}))
            assert not extra, (operation_id, "undeclared", sorted(extra))
        jsonschema.validate(body, branch)
