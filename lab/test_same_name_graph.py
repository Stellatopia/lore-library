"""LL #60: two originals with one file name in one library on the graph path.

Graph environment. From ``lab``: ``PYTHONPATH=..:. python -m unittest test_same_name_graph``.
"""

import tempfile
import unittest

from light import build, ingest
from membership import Scope, Source
from network import compare, curated_edges

WEST, EAST = "west", "east"
NAME = "guide.md"


def libraries():
    return {
        WEST: [
            ("Aster", Source(WEST, NAME, 1, "Aster drains to Birch")),
            ("Cedar", Source(WEST, NAME, 1, "Cedar drains to Dahlia")),
        ],
        EAST: [
            ("Birch", Source(EAST, NAME, 1, "Birch is a basin")),
            ("Dahlia", Source(EAST, NAME, 1, "Dahlia is a basin")),
        ],
    }


class SameNameGraph(unittest.IsolatedAsyncioTestCase):
    async def test_two_originals_under_one_name_are_imported_as_two_nodes(self):
        live = libraries()
        scope = Scope([WEST, EAST])
        scope.add(WEST)
        scope.add(EAST)
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = await ingest(tmp, scope, live)
            self.assertEqual(sorted(snapshot), ["Aster", "Birch", "Cedar", "Dahlia"])
            ids = [live[WEST][0][1].ref(1)["source_id"], live[WEST][1][1].ref(1)["source_id"]]
            self.assertEqual(len(set(ids)), 2)  # one file name in west, two sources
            edges = list(curated_edges(snapshot))
            self.assertEqual(
                sorted(edges), [("Aster", "drains to", "Birch"), ("Cedar", "drains to", "Dahlia")]
            )
            graph = await build(tmp, "network", snapshot, edges)
            try:
                for question, start, end in [
                    ("Where does Aster drain?", "Aster", "Birch"),
                    ("Where does Cedar drain?", "Cedar", "Dahlia"),
                ]:
                    with self.subTest(question=question):
                        found = await compare(question, graph, snapshot, scope, live)
                        self.assertEqual(
                            (found["path"], [s["library_id"] for s in found["sources"]]),
                            ([start, end], [WEST, EAST]),
                        )
                        self.assertIn(start, found["keywords"])
                # Withdrawing one of west's two originals closes its relation only.
                live[WEST] = [item for item in live[WEST] if item[0] != "Cedar"]
                cedar = await compare("Where does Cedar drain?", graph, snapshot, scope, live)
                self.assertEqual((cedar["path"], cedar["sources"]), ([], []))
                aster = await compare("Where does Aster drain?", graph, snapshot, scope, live)
                self.assertEqual(
                    (aster["path"], [s["library_id"] for s in aster["sources"]]),
                    (["Aster", "Birch"], [WEST, EAST]),
                )
                live[WEST].append(("Cedar", Source(WEST, NAME, 2, "Cedar drains to Elm")))
                changed = await compare("Where does Cedar drain?", graph, snapshot, scope, live)
                self.assertEqual(
                    (changed["path"], changed["sources"]), ([], [])
                )  # a revision is not the same original
                view = await graph.get_knowledge_graph("Aster", max_depth=1)
                self.assertEqual(sorted(edge.target for edge in view.edges), ["Birch"])
            finally:
                await graph.finalize_storages()
