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
)
from lore_library import contracts
from lore_library.app import create_app
from lore_library.config import FILES
from lore_library.files_api import served_contract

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
