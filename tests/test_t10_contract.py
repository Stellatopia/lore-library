"""F17-T10 (LIB-01–09): OpenAPI 3.1 contract validity and conformance of the served API."""

import json
import pathlib
import uuid

import jsonschema
from openapi_spec_validator import validate as validate_spec

from conftest import PREFIX, assert_etag, assert_library, assert_problem

CONTRACT_PATH = (
    pathlib.Path(__file__).resolve().parents[1] / "specs/contracts/library-management.openapi.json"
)
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
# Additive capability contracts share the served API with the accepted library contract.
CAPABILITIES = [
    json.loads(path.read_text(encoding="utf-8"))
    for path in sorted(CONTRACT_PATH.parent.glob("*.openapi.json"))
    if path.name != "library-management.openapi.json"
]
METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
COLLECTION = "/v1/libraries"
ITEM = "/v1/libraries/{library_id}"


def deref(schema):
    """Inline local ``$ref`` links so a schema can be validated on its own."""
    if isinstance(schema, dict):
        if set(schema) == {"$ref"}:
            node = CONTRACT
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


def test_contract_is_valid_openapi_31_with_conforming_examples():
    assert CONTRACT["openapi"] == "3.1.0"
    validate_spec(CONTRACT)
    count = 0
    for item in CONTRACT["paths"].values():
        for method, operation in item.items():
            if method not in METHODS:
                continue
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
    assert count > 0  # Validate every declared example, not a fixed example count.
    assert not any(method == "delete" for item in CONTRACT["paths"].values() for method in item)


def operation_summaries(spec):
    """Comparable route facts: what a client can address and what each operation declares."""
    result = {}
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if method not in METHODS:
                continue
            parameters = item.get("parameters", []) + operation.get("parameters", [])
            request = operation.get("requestBody", {})
            result[(method, path)] = {
                "operationId": operation.get("operationId"),
                "parameters": sorted((p["name"], p["in"], p.get("required", False)) for p in parameters),
                "request_required": request.get("required", False),
                "request_types": sorted(request.get("content", {})),
                "responses": {
                    code: sorted(response.get("content", {}))
                    for code, response in operation["responses"].items()
                },
                "headers": {
                    code: sorted(response.get("headers", {}))
                    for code, response in operation["responses"].items()
                },
            }
    return result


def test_served_routes_match_the_contract(libraries):
    served = libraries.c.get("/openapi.json")
    assert served.status_code == 200
    assert served.json()["openapi"] == "3.1.0"
    from lore_library.app import create_app

    assert served.json() == create_app().openapi()  # the served document is the application's
    assert set(served.json()["paths"]) == set(CONTRACT["paths"]) | {
        path for contract in CAPABILITIES for path in contract["paths"]
    }
    actual = operation_summaries(served.json())
    expected = operation_summaries(CONTRACT)
    for contract in CAPABILITIES:
        expected = expected | operation_summaries(contract)
    assert set(actual) == set(expected)
    for operation, facts in expected.items():
        assert actual[operation] == facts, operation


def conform(method, path, response):
    """The response is one the contract declares for this operation, and conforms to it."""
    code = str(response.status_code)
    operation = CONTRACT["paths"][path][method]
    assert code in operation["responses"], (method, path, code, response.text)
    declared = operation["responses"][code]
    media = "application/problem+json" if response.status_code >= 400 else "application/json"
    assert response.headers["content-type"].startswith(media), (method, path, code)
    assert media in declared["content"], (method, path, code)
    jsonschema.validate(response.json(), deref(declared["content"][media]["schema"]))
    for name, header in declared.get("headers", {}).items():
        assert name in response.headers, (method, path, code, name)
        jsonschema.validate(response.headers[name], deref(header["schema"]))


def test_representative_flow_on_loopback_conforms_to_contract(libraries):
    c = libraries.c
    created = c.post(COLLECTION, json={"name": PREFIX + "contract"})
    conform("post", COLLECTION, created)
    assert created.status_code == 201
    assert created.headers["Location"] == f"{ITEM.format(library_id=created.json()['id'])}"
    item = ITEM.format(library_id=created.json()["id"])

    got = c.get(item)
    conform("get", ITEM, got)
    assert got.status_code == 200 and got.json() == created.json()
    assert_etag(got, 1)

    listed = c.get(COLLECTION, params={"status": "all", "limit": 1})
    conform("get", COLLECTION, listed)
    assert listed.status_code == 200

    updated = c.patch(item, json={"description": "per contract"}, headers={"If-Match": '"1"'})
    conform("patch", ITEM, updated)
    assert updated.status_code == 200 and updated.json()["revision"] == 2
    archived = c.post(f"{item}/archive", headers={"If-Match": '"2"'})
    conform("post", f"{ITEM}/archive", archived)
    assert archived.status_code == 200 and archived.json()["status"] == "archived"
    restored = c.post(f"{item}/restore", headers={"If-Match": '"3"'})
    conform("post", f"{ITEM}/restore", restored)
    assert restored.status_code == 200 and restored.json()["status"] == "active"
    assert_library(created.json())

    unknown = ITEM.format(library_id=uuid.uuid4())
    json_headers = {"Content-Type": "application/json"}
    for method, template, url, headers, content, params in (
        ("get", ITEM, unknown, {}, None, None),
        ("patch", ITEM, unknown, {"If-Match": '"1"', **json_headers}, b'{"name": "x"}', None),
        ("get", ITEM, ITEM.format(library_id="not-a-uuid"), {}, None, None),
        ("get", COLLECTION, COLLECTION, {}, None, {"limit": 0}),
        ("post", COLLECTION, COLLECTION, json_headers, b"{", None),
        ("patch", ITEM, item, json_headers, b"{", None),
        ("patch", ITEM, item, {"If-Match": '"9"', **json_headers}, b'{"name": "x"}', None),
        ("patch", ITEM, item, {**json_headers}, b'{"name": "x"}', None),
        ("patch", ITEM, item, {"If-Match": "*", **json_headers}, b'{"name": "x"}', None),
        ("post", f"{ITEM}/archive", f"{item}/archive", {}, None, None),
    ):
        response = c.request(method.upper(), url, headers=headers, content=content, params=params)
        conform(method, template, response)
        assert_problem(response, response.status_code)

    assert c.post(f"{item}/archive", headers={"If-Match": '"4"'}).status_code == 200
    conflict = c.patch(item, json={"name": PREFIX + "no"}, headers={"If-Match": '"5"'})
    conform("patch", ITEM, conflict)
    assert_problem(conflict, 409)
