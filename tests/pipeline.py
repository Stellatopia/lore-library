"""Shared builders and checks for the knowledge-pipeline tests.

The model is the scripted driver (``fake_opencode``) acting through the real runtime tool API;
PostgreSQL, the managed source root and QMD are real. Everything here is synthetic.
"""

import json
import re

import jsonschema

from conftest import ROOT

CONTRACT = json.loads((ROOT / "specs/contracts/knowledge-pipeline.openapi.json").read_text())
KIND = "urn:lorelibrary:problem:"
CITE = re.compile(
    r"\[\[src:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})#L(\d+)(?:-L(\d+))?\]\]"
)
POLICY = b"# POL-001\n\n- Owner: Ada Lovelace\n- Limit: 2,500 USD\n- Review: 2026-02-01\n"
ROSTER = b"# ORG-001\n\n- Finance Controller: Grace Hopper\n- Expenses Clerk: Bob Stone\n"
DENIED = {401, 403, 422}  # a refused runtime call; the exact code is not part of the contract


def deref(node):
    """Inline local ``$ref`` links of the knowledge contract."""
    if isinstance(node, dict):
        if set(node) == {"$ref"}:
            value = CONTRACT
            for segment in node["$ref"][2:].split("/"):
                value = value[segment]
            return deref(value)
        return {key: deref(item) for key, item in node.items()}
    if isinstance(node, list):
        return [deref(item) for item in node]
    return node


def validate(instance, schema):
    jsonschema.validate(instance, deref(CONTRACT["components"]["schemas"][schema]))
    return instance


# -- model steps (see fake_opencode for the action forms) ------------------------


def cite(source, start, end=None):
    """Wiki citation of one original line or inclusive range, by source UUID."""
    return f"[[src:{source['id']}#L{start}" + (f"-L{end}" if end else "") + "]]"


def topic(slug, sources, scope="Restate the explicit rules of these documents."):
    return {
        "slug": slug,
        "title": slug.replace("-", " ").title(),
        "scope": scope,
        "sources": [source["id"] for source in sources],
    }


def plan_step(*topics):
    return [{"call": ["POST", "/plan", {"plan": {"topics": list(topics)}}]}]


def article_step(filename, text):
    return [{"call": ["POST", "/wiki", {"filename": filename, "content": text}]}]


def article(title, *citations, extra=""):
    body = "\n".join(
        f"- Fact {number}: the purchase limit is stated here. {citation}"
        for number, citation in enumerate(citations, 1)
    )
    return f"# {title}\n\nOverview.\n\n{body}\n{extra}"


def ref(source, start, end=None, **extra):
    return {"source_id": source["id"], "start_line": start, "end_line": end or start, **extra}


def read_step(*refs):
    """The model reads original lines through the ``read_source`` tool."""
    return [{"call": ["POST", "/resolve", {"source_ref": item}]} for item in refs]


def search_step(query):
    return [{"call": ["POST", "/search", {"query": query}]}]


def answer_step(text, *refs):
    """The model's final answer: prose, then the ``REFS:`` line naming what it relied on."""
    return [{"text": f"{text}\n\nREFS: {json.dumps(list(refs))}"}]


# -- served operations -----------------------------------------------------------


def prepared(rig, sources=(("POL-001.md", POLICY), ("ORG-001.md", ROSTER))):
    """A new library with the given originals uploaded; returns (library, source metadata list)."""
    library = rig.library()
    return library, [rig.upload(library["id"], name, content) for name, content in sources]


def generate(rig, library_id):
    """The generation report as served; contract conformance is asserted separately."""
    response = rig.c.post(rig.url(library_id) + "/wiki/generate")
    assert response.status_code == 200, response.text
    return response.json()


def wiki(rig, library_id):
    response = rig.c.get(rig.url(library_id) + "/wiki")
    assert response.status_code == 200, response.text
    return {item["filename"]: item for item in response.json()["items"]}


def article_text(rig, library_id, filename):
    response = rig.c.get(rig.url(library_id) + "/wiki/" + filename)
    assert response.status_code == 200, response.text
    return response.text


def resolve(rig, library_id, source_ref, context_lines=None):
    body = {"source_ref": source_ref}
    if context_lines is not None:
        body["context_lines"] = context_lines
    response = rig.c.post(rig.url(library_id) + "/sources/resolve", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def resolvable_in_full(rig, library_id, reference):
    """Resolve an emitted reference with its canonical fields; return its exact original text."""
    result = resolve(
        rig,
        library_id,
        {key: reference[key] for key in ("source_id", "start_line", "end_line", "version", "content_sha256")},
    )
    assert result["status"] == "resolved" and result["content_hash_verified"] is True, (reference, result)
    assert (result["start_line"], result["end_line"]) == (reference["start_line"], reference["end_line"])
    assert all(
        result[key] == reference[key]
        for key in ("library_id", "source_id", "version", "filename", "content_sha256")
    )
    return result["text"]


def every_citation_resolves(rig, library_id, text):
    """Every citation in a stored article is UUID-based and resolves in full; nothing else is left."""
    citations = CITE.findall(text)
    assert citations, text
    for source_id, start, end in citations:
        reference = {
            "library_id": library_id,
            "source_id": source_id,
            "version": 1,
            "start_line": int(start),
            "end_line": int(end or start),
            "content_sha256": next(s["sha256"] for s in rig_sources(rig, library_id) if s["id"] == source_id),
            "filename": next(s["filename"] for s in rig_sources(rig, library_id) if s["id"] == source_id),
        }
        assert resolvable_in_full(rig, library_id, reference) is not None
    assert "[[src:" not in CITE.sub("", text) and "UNVERIFIED" not in text, text


def rig_sources(rig, library_id):
    response = rig.c.get(rig.url(library_id) + "/sources", params={"limit": 100})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def search(rig, library_id, query, top_k=None):
    body = {"query": query}
    if top_k is not None:
        body["top_k"] = top_k
    response = rig.c.post(rig.url(library_id) + "/search", json=body)
    return response  # contract conformance is asserted by test_pipeline_conformance


def ask(rig, library_id, question):
    response = rig.c.post(rig.url(library_id) + "/ask", json={"question": question})
    assert response.status_code == 200, response.text
    return response.json()
