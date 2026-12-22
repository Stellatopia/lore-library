"""The OpenAPI contracts and the application that serves them.

A storage has a directory of contracts: one file per capability, ``*.openapi.json``, directly below
it. The service serves them merged into one document. Sub-directories are not read, so the contracts
of the ``postgres`` storage (``specs/contracts/``) and those of ``files`` (``specs/contracts/files/``)
do not see each other.
"""

import json
from pathlib import Path

from fastapi import routing

SPECS = Path(__file__).resolve().parents[1] / "specs/contracts"


def merged(directory, primary):
    """One document out of the contracts directly below ``directory``: ``primary`` names the one
    that gives the frame (``info``, ``servers``) and comes first; every other is an additive
    capability. Paths are never shared, and a component of the same kind and name is the same in
    every contract that has it."""
    paths = sorted(directory.glob("*.openapi.json"), key=lambda path: path.name != primary)
    assert paths and paths[0].name == primary, f"{primary} is not below {directory}"
    document = json.loads(paths[0].read_text(encoding="utf-8"))
    for path in paths[1:]:
        capability = json.loads(path.read_text(encoding="utf-8"))
        assert not set(capability["paths"]) & set(document["paths"]), path  # capabilities never overlap
        document["paths"].update(capability["paths"])
        for kind, items in capability.get("components", {}).items():
            for name, schema in items.items():
                current = document.setdefault("components", {}).setdefault(kind, {}).setdefault(name, schema)
                assert current == schema, f"component {kind}/{name} differs in {path.name}"
    return document


def declared(contract):
    """``(method, path, operation id)`` of every operation the contract declares."""
    return {
        (method.upper(), path, operation["operationId"])
        for path, item in contract["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and "operationId" in operation
    }


def registered(app):
    """``(method, path, operation id)`` of every operation ``app`` publishes in its document: those
    hung on the application and those of the routers it includes, at the path they are served."""
    return {
        (method, context.path, context.operation_id)
        for context in routing.iter_route_contexts(app.routes)
        if getattr(context, "include_in_schema", False)
        for method in context.methods
    }


def assert_registered(app, contract):
    """Refuse an application that registers an operation the contract does not declare, or the other
    way round: this is a contract-first API, and the contract is published, not generated."""
    if registered(app) != declared(contract):
        raise ValueError("Registered operations differ from the API contract")
