import unittest

from network import demo


class Relation(unittest.IsolatedAsyncioTestCase):
    async def test_relation(self):
        first, removed, stale = await demo()
        self.assertEqual(first["keywords"], ["Aster"])
        self.assertEqual(first["path"], ["Aster", "Birch"])
        self.assertEqual([s["library_id"] for s in first["sources"]], ["west", "east"])
        self.assertEqual(len({s["source_id"] for s in first["sources"]}), 2)
        for item in [removed, stale]:
            self.assertEqual(item["path"], [])
            self.assertEqual(item["sources"], [])
        self.assertNotIn("Birch", str(removed))
