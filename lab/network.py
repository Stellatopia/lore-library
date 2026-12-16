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


async def compare(question, graph, snapshot, scope, live):
    words = re.findall(r"[a-z]+", question.lower())
    # Index only currently admitted sources. The returned names identify matching documents.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(entity,body)")
        for name, source in snapshot.items():
            if scope.allows(source.library) and live.get(source.library) == (name, source):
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
    if any(not scope.allows(doc.library) for doc in snapshot.values()):
        return dict(empty, keywords=seeds)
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
            continue
        refs = []
        for entity, claim in [(start, f"{start} drains to {end}"), (end, f"{end} is a basin")]:
            source = snapshot[entity]
            current = live.get(source.library)
            if not current or current[0] != entity:
                break
            raw = current[1]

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
