"""One-hop query over an approved LightRAG graph, with live evidence checks."""

import asyncio
import json
import re
import sqlite3
import tempfile
from contextlib import closing

from evidence import choose_ref
from light import build, ingest
from membership import Scope, Source


def curated_edges(sources):
    for left, src in sources.items():
        for right, dst in sources.items():
            if (
                src.library != dst.library
                and src.text == f"{left} drains to {right}"
                and dst.text == f"{right} is a basin"
            ):
                yield left, "drains to", right


def current_original(live, library, entity):
    """The original a library holds for this entity now, or None when it holds none.

    ``live[library]`` is one ``(entity, original)`` or a list of them when the library has several
    originals under one file name.
    """
    held = live.get(library)
    for name, source in held if isinstance(held, list) else [held] if held else []:
        if name == entity:
            return source
    return None


async def compare(question, graph, snapshot, scope, live):
    words = re.findall(r"[a-z]+", question.lower())
    # Index only currently admitted sources. The returned names identify matching documents.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(entity,body)")
        for name, source in snapshot.items():
            if scope.allows(source.library) and current_original(live, source.library, name) == source:
                db.execute("INSERT INTO docs VALUES (?,?)", (name, source.text))
        terms = " OR ".join(f'"{w}"' for w in words if w not in {"does", "where"})
        seeds = (
            [r[0] for r in db.execute("SELECT entity FROM docs WHERE docs MATCH ? ORDER BY rank", (terms,))]
            if terms
            else []
        )
    empty = dict(keywords=[], path=[], sources=[])
    if len(seeds) != 1:
        return empty
    start = seeds[0]
    view = await graph.get_knowledge_graph(start, max_depth=1)
    if not scope.allows(snapshot[start].library):
        return empty
    empty["keywords"] = [start]
    if question != f"Where does {start} drain?":
        return empty
    for edge in view.edges:
        if start not in (edge.source, edge.target) or edge.properties.get("description") != "drains to":
            continue
        end = edge.target if edge.source == start else edge.source
        if end not in snapshot or not scope.allows(snapshot[end].library):
            continue  # this relation depends on a library that is out; the relation is refused
        # The edge itself must come from the verified original of the first member: the store
        # keeps the digest of that original's text and its file name (see trace_venue). An edge
        # without them may be stale or injected, so its relation is refused.
        from lightrag.utils import compute_mdhash_id, sanitize_text_for_encoding

        first = snapshot[start]
        provenance = compute_mdhash_id(sanitize_text_for_encoding(first.text), prefix="chunk-")
        if (
            edge.properties.get("source_id") != provenance
            or edge.properties.get("file_path") != first.filename
        ):
            continue
        refs = []
        for entity, claim in [(start, f"{start} drains to {end}"), (end, f"{end} is a basin")]:
            source = snapshot[entity]
            raw = current_original(live, source.library, entity)
            if raw is None:
                break

            def resolve(_, raw=raw):
                return dict(raw.ref(1), status="resolved", content_hash_verified=True, text=raw.text)

            ref = choose_ref(
                source.library, {}, [source.ref(1)], resolve, lambda line, claim=claim: line == claim
            )
            if not ref:
                break
            refs.append(ref)
        if len(refs) == 2:
            return dict(keywords=[start], path=[start, end], sources=refs)
    return empty


async def demo():
    scope = Scope(["east", "west"])
    live = {
        "west": ("Aster", Source("west", "guide.md", 1, "Aster drains to Birch")),
        "east": ("Birch", Source("east", "guide.md", 1, "Birch is a basin")),
    }
    for key in live:
        scope.add(key)
    with tempfile.TemporaryDirectory() as root:
        snapshot = await ingest(root, scope, live)
        graph = await build(root, "network", snapshot, list(curated_edges(snapshot)))
        try:

            async def query():
                return await compare("Where does Aster drain?", graph, snapshot, scope, live)

            first = await query()
            scope.remove("east")
            removed = await query()
            scope.add("east")
            live["east"] = ("Birch", Source("east", "guide.md", 2, "Birch is a ridge"))
            return first, removed, await query()
        finally:
            await graph.finalize_storages()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(demo()), indent=2))


def venue_graph(scope, live):
    """Import two explicit relation forms. Reject ambiguous ownership."""
    nodes, refs, edges = {}, {}, []
    for key in scope.snapshot():
        doc = live[key]
        if doc.library != key:
            raise ValueError("library")
        for line, text in enumerate(doc.text.splitlines(), 1):
            for pattern, label in [
                (r"(.+?) ?的场地编号是 ([A-Z][a-zA-Z0-9]+)。", "venue"),
                (r"([A-Z][a-zA-Z0-9]+) 所在园区是 ?(.+?)。", "park"),
            ]:
                match = re.fullmatch(pattern, text)
                if match:
                    left, right = match.groups()
                    if left in nodes:
                        raise ValueError("ambiguous subject")
                    nodes[left] = doc
                    edge = (left, label, right)
                    edges.append(edge)
                    refs[edge] = doc.ref(line)
    for left, _, right in edges:
        nodes.setdefault(right, nodes[left])
    return nodes, edges, refs


async def trace_venue(question, search, scope, live, refs):
    """Recheck both original lines and live permissions after graph I/O."""
    empty = dict(keywords=[], answer=None, path=[], sources=[])
    match = re.fullmatch(r"(.+?)所在的园区是什么？", question)
    if not match:
        return empty
    start = match[1]
    view = await search(start)
    nodes, _, current = venue_graph(scope, live)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(entity)")
        db.executemany("INSERT INTO docs VALUES (?)", [(name,) for name in nodes])
        query = '"' + start.replace('"', '""') + '"'
        empty["keywords"] = [r[0] for r in db.execute("SELECT entity FROM docs WHERE docs MATCH ?", (query,))]
    path, sources = [start], []
    for label in ["venue", "park"]:
        matches = []
        for edge in view.edges:
            if path[-1] not in (edge.source, edge.target):
                continue
            end = edge.target if edge.source == path[-1] else edge.source
            key = path[-1], label, end
            ref = refs.get(key)
            if not ref or current.get(key) != ref:
                continue
            if edge.properties.get("description") != label:
                continue
            from lightrag.utils import compute_mdhash_id, sanitize_text_for_encoding

            content = sanitize_text_for_encoding(live[ref["library_id"]].text)
            if edge.properties.get("source_id") != compute_mdhash_id(content, prefix="chunk-"):
                continue
            if edge.properties.get("file_path") != ref["filename"]:
                continue
            matches.append((end, ref))
        if len(matches) != 1:
            return empty
        end, ref = matches[0]
        path.append(end)
        sources.append(ref)
    return dict(empty, path=path, sources=sources, answer=path[-1])
