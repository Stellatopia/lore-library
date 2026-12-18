"""LL #60 step 4 on the graph path: each relation is confirmed item by item, not by closing the graph.

Graph environment. From ``lab``: ``PYTHONPATH=..:. python -m unittest test_graph_scope``. The fixture
is the one of ``test_graph_withdrawal``: two independent relations in one graph, Aster drains to
Birch (west and east) and Cedar drains to Dahlia (north and south).
"""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from membership import Scope
from network import compare
from test_graph_withdrawal import NAMES, closed, graph_for, libraries, libraries_of

ASTER, CEDAR = "Where does Aster drain?", "Where does Cedar drain?"


class RelationScope(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.live = libraries()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    async def scenario(self, approved=NAMES, state=None):
        scope = Scope(approved, state)
        for name in approved:
            scope.add(name)
        graph, snapshot = await graph_for(self.tmp.name, "relations", scope, self.live)
        self.addAsyncCleanup(graph.finalize_storages)
        return scope, graph, snapshot

    async def check_both(self, scope, graph, snapshot):
        return (
            await compare(ASTER, graph, snapshot, scope, self.live),
            await compare(CEDAR, graph, snapshot, scope, self.live),
        )

    async def test_removing_one_library_closes_only_its_relation(self):
        scope, graph, snapshot = await self.scenario()
        aster, cedar = await self.check_both(scope, graph, snapshot)
        self.assertEqual((aster["path"], libraries_of(aster)), (["Aster", "Birch"], ["west", "east"]))
        self.assertEqual((cedar["path"], libraries_of(cedar)), (["Cedar", "Dahlia"], ["north", "south"]))

        scope.remove("east")

        aster, cedar = await self.check_both(scope, graph, snapshot)
        self.assertEqual(aster, closed(["Aster"]))  # no path, no source, no Birch anywhere
        self.assertNotIn("Birch", str(aster))
        self.assertEqual((cedar["path"], libraries_of(cedar)), (["Cedar", "Dahlia"], ["north", "south"]))
        self.assertEqual(cedar["sources"], [self.live[k][1].ref(1) for k in ("north", "south")])
        self.assertNotIn("Birch", str(cedar))

    async def test_the_same_holds_for_the_other_relation_and_for_both(self):
        scope, graph, snapshot = await self.scenario()
        scope.remove("north")
        aster, cedar = await self.check_both(scope, graph, snapshot)
        self.assertEqual(aster["path"], ["Aster", "Birch"])
        self.assertEqual(cedar, closed([]))  # its first member is out, so no keyword is matched either
        scope.remove("east")
        aster, cedar = await self.check_both(scope, graph, snapshot)
        self.assertEqual((aster, cedar), (closed(["Aster"]), closed([])))

    async def test_a_changed_original_closes_only_its_relation(self):
        scope, graph, snapshot = await self.scenario()
        self.live["east"] = ("Birch", replace(self.live["east"][1], version=2, text="Birch is a ridge"))
        aster, cedar = await self.check_both(scope, graph, snapshot)
        self.assertEqual(aster, closed(["Aster"]))
        self.assertEqual(cedar["path"], ["Cedar", "Dahlia"])

    async def test_after_a_restart_and_after_a_rebuild(self):
        state = Path(self.tmp.name) / "members.json"
        scope, graph, snapshot = await self.scenario(state=state)
        scope.remove("east")
        reopened = Scope(NAMES, state)
        aster, cedar = await self.check_both(reopened, graph, snapshot)
        self.assertEqual(aster, closed(["Aster"]))
        self.assertEqual(cedar["path"], ["Cedar", "Dahlia"])
        await graph.finalize_storages()
        rebuilt, fresh = await graph_for(self.tmp.name, "rebuilt", reopened, self.live)
        try:
            aster, cedar = await self.check_both(reopened, rebuilt, fresh)
            self.assertEqual(aster, closed(["Aster"]))
            self.assertEqual(cedar["path"], ["Cedar", "Dahlia"])
            self.assertEqual(libraries_of(cedar), ["north", "south"])
        finally:
            await rebuilt.finalize_storages()

    async def test_an_edge_without_the_provenance_of_the_verified_original_is_refused(self):
        scope, _, snapshot = await self.scenario()
        aster, birch = self.live["west"][1], self.live["east"][1]
        from lightrag.utils import compute_mdhash_id, sanitize_text_for_encoding

        chunk = compute_mdhash_id(sanitize_text_for_encoding(aster.text), prefix="chunk-")
        own = {"description": "drains to", "source_id": chunk, "file_path": "guide.md"}
        good = SimpleNamespace(source="Aster", target="Birch", properties=dict(own))

        async def view(edges):
            async def get_knowledge_graph(_start, **_options):
                return SimpleNamespace(edges=list(edges))

            return SimpleNamespace(get_knowledge_graph=get_knowledge_graph)

        found = await compare(ASTER, await view([good]), snapshot, scope, self.live)
        self.assertEqual(found["path"], ["Aster", "Birch"])
        for label, changed in [
            ("other text", dict(own, source_id=compute_mdhash_id(birch.text, prefix="chunk-"))),
            ("no source", {"description": "drains to", "file_path": "guide.md"}),
            ("other file", dict(own, file_path="other.md")),
            ("no file", {"description": "drains to", "source_id": chunk}),
            ("injected edge", {"description": "drains to"}),
        ]:
            with self.subTest(edge=label):
                edge = SimpleNamespace(source="Aster", target="Birch", properties=changed)
                result = await compare(ASTER, await view([edge]), snapshot, scope, self.live)
                self.assertEqual(result, closed(["Aster"]))
                self.assertNotIn("Birch", str(result))

    async def test_an_affected_relation_is_refused_while_an_unverifiable_member_exists(self):
        """Protection stays: a member that cannot be checked closes every relation that could touch it."""
        scope, graph, snapshot = await self.scenario()
        del self.live["east"]  # the library is still admitted, but its current original is unknown
        aster, cedar = await self.check_both(scope, graph, snapshot)
        self.assertEqual(aster, closed(["Aster"]))
        self.assertEqual(cedar["path"], ["Cedar", "Dahlia"])  # the other relation proves its own two members
