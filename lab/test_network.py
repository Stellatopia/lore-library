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

    async def test_cross_library(self):
        import tempfile
        from dataclasses import replace

        from light import build
        from membership import Scope, Source
        from network import trace_venue, venue_graph

        live = {
            s.library: s
            for s in [
                Source("Other", "guide.md", 9, "场地清单\nH72 所在园区是石门。\n"),
                Source("North", "guide.md", 3, "项目清单\n纸鸢展的场地编号是 H72。\n开放日为周六。\n"),
                Source("South", "guide.md", 8, "场地清单\nH72 所在园区是松湾。\n"),
            ]
        }
        scope = Scope(["North", "South"])
        for name in ["North", "South"]:
            scope.add(name)
        nodes, edges, refs = venue_graph(scope, live)
        self.assertNotIn("石门", nodes)
        with tempfile.TemporaryDirectory() as tmp:
            graph = await build(tmp, "places", nodes, edges)
            try:
                for case in range(10, 15):
                    with self.subTest(case="LL" + str(case)):
                        scope.add("South")
                        if case == 11:
                            scope.remove("South")
                        current = live if case != 13 else dict(live, South=replace(live["South"], version=9))

                        async def search(term, case=case):
                            view = await graph.get_knowledge_graph(term, max_depth=2)
                            if case == 12:
                                scope.remove("South")
                            return view

                        result = await trace_venue(
                            "纸鸢展所在的园区是什么？",
                            search,
                            scope,
                            current,
                            refs if case != 14 else dict(list(refs.items())[:1]),
                        )
                        print(case, result)
                        self.assertEqual(result["keywords"], ["纸鸢展"])
                        self.assertNotIn("石门", str(result))
                        self.assertEqual(result["answer"], "松湾" if case == 10 else None)
                        self.assertEqual(result["path"], ["纸鸢展", "H72", "松湾"] if case == 10 else [])
                        self.assertEqual(
                            result["sources"],
                            [live[k].ref(2) for k in ["North", "South"]] if case == 10 else [],
                        )
                        if case != 10:
                            self.assertNotIn("松湾", str(result))
            finally:
                await graph.finalize_storages()
