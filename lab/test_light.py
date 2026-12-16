import tempfile
import unittest

from light import build
from membership import Scope, Source


class Libraries(unittest.IsolatedAsyncioTestCase):
    async def test_two_independent_libraries(self):
        with tempfile.TemporaryDirectory() as root:
            scope = Scope({"east", "west"})
            for name, place, other in [("west", "Aster", "Birch"), ("east", "Birch", "Aster")]:
                scope.add(name)
                source = Source(name, "guide.md", 1, place + " summit")
                rag = await build(root, name, {place: source})
                try:
                    graph = await rag.get_knowledge_graph(place)
                    self.assertEqual([node.id for node in graph.nodes], [place])
                    self.assertFalse((await rag.get_knowledge_graph(other)).nodes)
                finally:
                    await rag.finalize_storages()
            scope.remove("west")
            self.assertEqual(scope.snapshot(), ("east",))
