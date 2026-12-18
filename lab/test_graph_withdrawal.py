"""LL #60 step 4: relation edges, removal, restart and rebuild on the candidate's graph path.

Needs the graph environment (``lab/graph-requirements.txt`` in a Python 3.12 venv). From ``lab``:

    PYTHONPATH=..:. python -m unittest test_graph_withdrawal

Runs the candidate's own ``Scope``, ``build``, ``ingest``, ``curated_edges`` and ``compare`` with
deterministic local embeddings and no model. Two independent relations share one graph so that a
removal can be checked against an unaffected subject. Not collected by ``tests/test_lab.py``.
Per-relation authorization is checked in ``test_graph_scope.py``.
"""

import tempfile
import unittest
from pathlib import Path

from light import build, ingest
from membership import Scope, Source
from network import compare, curated_edges

NAMES = ["west", "east", "north", "south"]


def libraries():
    """Two relations: Aster drains to Birch (west and east), Cedar drains to Dahlia (north and south)."""
    return {
        "west": ("Aster", Source("west", "guide.md", 1, "Aster drains to Birch")),
        "east": ("Birch", Source("east", "guide.md", 1, "Birch is a basin")),
        "north": ("Cedar", Source("north", "guide.md", 1, "Cedar drains to Dahlia")),
        "south": ("Dahlia", Source("south", "guide.md", 1, "Dahlia is a basin")),
    }


async def graph_for(root, name, scope, live):
    """A graph built as the candidate builds it: ingest under the scope, then the curated edges."""
    snapshot = await ingest(root, scope, live)
    return await build(root, name, snapshot, list(curated_edges(snapshot))), snapshot


def libraries_of(result):
    return [source["library_id"] for source in result["sources"]]


def closed(keywords):
    """The candidate's answer when it refuses: the matched keyword only, no path and no source."""
    return dict(keywords=keywords, path=[], sources=[])


class GraphWithdrawal(unittest.IsolatedAsyncioTestCase):
    async def test_removed_library_leaves_no_path_or_source_on_a_stale_graph_and_after_restart(self):
        live = libraries()
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "members.json"
            scope = Scope(NAMES, state)
            for name in NAMES:
                scope.add(name)
            graph, snapshot = await graph_for(tmp, "stale", scope, live)
            try:
                aster = await compare("Where does Aster drain?", graph, snapshot, scope, live)
                self.assertEqual((aster["path"], libraries_of(aster)), (["Aster", "Birch"], ["west", "east"]))
                self.assertEqual(len({s["source_id"] for s in aster["sources"]}), 2)
                scope.remove("east")
                # The stale graph still holds the edge; the live permission alone closes the path.
                removed = await compare("Where does Aster drain?", graph, snapshot, scope, live)
                self.assertEqual(removed, closed(["Aster"]))
                self.assertNotIn("Birch", str(removed))
                self.assertEqual(
                    await compare("Where does Aster drain?", graph, snapshot, Scope(NAMES, state), live),
                    removed,
                )
            finally:
                await graph.finalize_storages()

    async def test_rebuild_for_the_new_membership_has_no_edge_of_the_removed_original(self):
        live = libraries()
        with tempfile.TemporaryDirectory() as tmp:
            scope = Scope(NAMES)
            for name in NAMES:
                scope.add(name)
            scope.remove("east")
            rebuilt, fresh = await graph_for(tmp, "rebuilt", scope, live)
            try:
                # The removed original is not imported at all, so nothing of it is there to return.
                self.assertEqual(set(fresh), {"Aster", "Cedar", "Dahlia"})
                self.assertEqual(list(curated_edges(fresh)), [("Cedar", "drains to", "Dahlia")])
                view = await rebuilt.get_knowledge_graph("Aster", max_depth=1)
                self.assertEqual([node.id for node in view.nodes], ["Aster"])
                self.assertEqual(list(view.edges), [])
                self.assertFalse((await rebuilt.get_knowledge_graph("Birch")).nodes)
                # The same holds when the older snapshot, which still lists Birch, is passed in.
                stale_snapshot = {entity: source for entity, source in live.values()}
                for passed in (fresh, stale_snapshot):
                    with self.subTest(snapshot="fresh" if passed is fresh else "stale"):
                        self.assertEqual(
                            await compare("Where does Aster drain?", rebuilt, passed, scope, live),
                            closed(["Aster"]),
                        )
            finally:
                await rebuilt.finalize_storages()

    async def test_readmission_restores_the_path_only_where_the_edge_exists(self):
        live = libraries()
        scope = Scope(["west", "east"])
        for name in ["west", "east"]:
            scope.add(name)
        with tempfile.TemporaryDirectory() as tmp:
            graph, snapshot = await graph_for(tmp, "pair", scope, live)
            try:
                scope.remove("east")
                self.assertEqual(
                    (await compare("Where does Aster drain?", graph, snapshot, scope, live))["path"], []
                )
                scope.add("east")
                restored = await compare("Where does Aster drain?", graph, snapshot, scope, live)
                self.assertEqual(
                    (restored["path"], libraries_of(restored)), (["Aster", "Birch"], ["west", "east"])
                )
            finally:
                await graph.finalize_storages()
            # A graph built while east was out has no edge to come back, even after readmission.
            only, _ = await graph_for(tmp, "single", Scope(["west"]), live)
            try:
                self.assertFalse((await only.get_knowledge_graph("Birch")).nodes)
            finally:
                await only.finalize_storages()

    async def test_a_failing_graph_lookup_raises_instead_of_answering_empty(self):
        live = libraries()
        scope = Scope(["west", "east"])
        for name in ["west", "east"]:
            scope.add(name)
        with tempfile.TemporaryDirectory() as tmp:
            _, snapshot = await graph_for(tmp, "outage", scope, live)

        class Outage:
            @staticmethod
            async def get_knowledge_graph(_start, **_options):
                raise OSError("synthetic graph outage")

        with self.assertRaises(OSError):
            await compare("Where does Aster drain?", Outage, snapshot, scope, live)
