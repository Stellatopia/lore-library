"""The graph view of a knowledge network's LightRAG index (issue #359).

LightRAG's graph endpoint names documents by its own ``file_source`` or by chunk ids derived from
the document id it assigned. Only the processed documents of the current build may be shown, and
each shown node and relation keeps the approved source documents it came from, so that the page
can link every piece of provenance back to its personal library. Pending mappings are never in a
build, and every source segment a graph item names must be in the current build with its approved
mapping; otherwise the whole item is dropped instead of being shown with its known sources only.
"""

import re

CHUNK_MARK = "-chunk-"
SEP = "<SEP>"
NODE_PAGE = 10  # nodes shown at first, and added per expansion
NEIGHBOR_PAGE = 10  # adjacent nodes shown under one node at first
MOST_PAGE = 200  # the most a page shows of either


def _text(value):
    return value if isinstance(value, str) else ""


def _display_text(value):
    """Display text of a description or keyword field, with LightRAG's separator as '；'."""
    text = _text(value)
    if SEP not in text:
        return text
    return "；".join(part.strip() for part in text.split(SEP) if part.strip())


def _pieces(value, *, split_on_space):
    """The strings of ``value``: one string or a list, possibly joined by LightRAG's separator."""
    if isinstance(value, list):
        raw = [item for item in value if isinstance(item, str)]
    elif isinstance(value, str):
        raw = [value]
    else:
        return []
    pattern = r"<SEP>|\s+" if split_on_space else r"<SEP>"
    found = []
    for item in raw:
        found.extend(part.strip() for part in re.split(pattern, item) if part.strip())
    return found


def _current_documents(documents):
    """The processed, not deleted documents of the current build, indexed by identity."""
    by_file_source = {}
    by_document_id = {}
    for document in documents:
        if document.get("status") != "processed" or document.get("deleted_at") is not None:
            continue
        by_file_source[document["file_source"]] = document
        document_id = document.get("document_id")
        if isinstance(document_id, str) and document_id:
            by_document_id[document_id] = document
    return by_file_source, by_document_id


def _approved_source(mappings, document):
    """Whether a raw document still has the approved mapping it was built from."""
    if document["kind"] != "raw":
        return True
    source_id = document.get("source_id")
    if not source_id:
        return False
    return any(
        mapping["library_id"] == document["library_id"]
        and mapping["source_id"] == source_id
        and mapping["path"] == document["path"]
        for mapping in mappings
        if mapping["status"] == "approved"
    )


def _documents_of(properties, by_file_source, by_document_id):
    """Every document named by ``properties``; ``None`` when any named segment is not in this build."""
    found = []
    seen = set()
    for file_source in _pieces(properties.get("file_path"), split_on_space=False):
        document = by_file_source.get(file_source)
        if document is None:
            return None
        if document["file_source"] not in seen:
            seen.add(document["file_source"])
            found.append(document)
    for identifier in _pieces(properties.get("source_id"), split_on_space=True):
        document = by_document_id.get(identifier)
        if document is None and CHUNK_MARK in identifier:
            document = by_document_id.get(identifier.rsplit(CHUNK_MARK, 1)[0])
        if document is None:
            return None
        if document["file_source"] not in seen:
            seen.add(document["file_source"])
            found.append(document)
    return found


def _sources(documents):
    return [
        {
            "library_id": document["library_id"],
            "kind": document["kind"],
            "path": document["path"],
            "source_id": document.get("source_id"),
        }
        for document in documents
    ]


def assemble_graph(documents, mappings, payload, *, bindings=None):
    """The displayable nodes, edges and adjacency of one LightRAG graph response.

    ``documents`` are the documents of the current build (``NetworkIndexService.status``),
    ``mappings`` the approved source mappings and ``payload`` what ``LightRAGClient.graph_data``
    returned. Only items with a current, approved provenance survive.
    """
    from lore_library.network.bound_index import resolve

    by_file_source, by_document_id = _current_documents(documents)

    def provenance(properties):
        documents = _documents_of(properties, by_file_source, by_document_id)
        if not documents or not all(_approved_source(mappings, document) for document in documents):
            return []
        return documents

    nodes = []
    for raw in payload["nodes"]:
        properties = raw["properties"]
        sources = provenance(properties)
        if not sources:
            continue
        name = _text(properties.get("entity_name")) or _text(properties.get("name")) or raw["id"]
        labels = [label for label in raw["labels"] or [] if label and label not in (name, raw["id"])]
        if not labels:
            entity_type = _text(properties.get("entity_type"))
            labels = [entity_type] if entity_type else []
        node = {
            "id": raw["id"],
            "name": name,
            "labels": labels,
            "description": _display_text(properties.get("description")),
            "sources": _sources(sources),
        }
        if bindings is not None:
            info = resolve(bindings, [d["file_source"] for d in sources], properties, raw["id"])
            if not info:
                continue
            node["binding"] = info
            node["name"] = " / ".join(dict.fromkeys(m["alias"] for m in info["evidence"][0]["mentions"]))
        nodes.append(node)
    nodes.sort(key=lambda node: (node["name"].lower(), node["id"]))
    names = {node["id"]: node["name"] for node in nodes}

    edges = []
    for raw in payload["edges"]:
        source, target = raw["source"], raw["target"]
        if source not in names or target not in names:
            continue
        properties = raw["properties"]
        documents = provenance(properties)
        if not documents:
            continue
        if bindings is not None:
            info = resolve(bindings, [d["file_source"] for d in documents], properties, source, target)
            if not info:
                continue
        edges.append(
            {
                **({"binding": info} if bindings is not None else {}),
                "source": source,
                "target": target,
                "description": _display_text(properties.get("description")),
                "keywords": _display_text(properties.get("keywords")),
                "weight": properties.get("weight"),
                "sources": _sources(documents),
            }
        )

    def edge_order(edge):
        return (names[edge["source"]].lower(), names[edge["target"]].lower(), edge["description"])

    edges.sort(key=edge_order)
    adjacency = {node["id"]: [] for node in nodes}
    for edge in edges:
        adjacency[edge["source"]].append(edge)
        if edge["target"] != edge["source"]:
            adjacency[edge["target"]].append(edge)
    for node_id, incident in adjacency.items():
        incident.sort(
            key=lambda edge: (
                names[edge["target"] if edge["source"] == node_id else edge["source"]].lower(),
                edge["description"],
            )
        )
    return {
        "nodes": nodes,
        "adjacency": adjacency,
        "names": names,
        "truncated": bool(payload.get("truncated")),
    }
