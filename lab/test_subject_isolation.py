"""LL #60: one question under two authorization scopes; a loss of access in one does not reach the other.

Graph environment. From ``lab``: ``PYTHONPATH=..:. python -m unittest test_subject_isolation``.
Two scopes share one graph, one snapshot and the same current originals. The candidate's graph
path keeps no state between calls (its keyword table is built per call), so there is no warm cache
to exercise across calls; the checks alternate the scopes many times instead and confirm that an
earlier result cannot be used after the access that produced it is gone.
"""

import tempfile
import unittest
from pathlib import Path

from membership import Scope
from network import compare
from test_evidence_integration import Library
from test_graph_withdrawal import NAMES, closed, graph_for, libraries, libraries_of

ASTER, CEDAR = "Where does Aster drain?", "Where does Cedar drain?"


def verifier(scope, live):
    """The resolver double with every current original registered, bound to one scope."""
    service = Library()
    for _entity, source in live.values():
        service.originals[source.ref(1)["source_id"]] = source
    return service.resolver(scope, [])


class SubjectIsolation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = libraries()

    async def both(self, scope, graph, snapshot):
        aster = await compare(ASTER, graph, snapshot, scope, self.live)
        cedar = await compare(CEDAR, graph, snapshot, scope, self.live)
        return aster, cedar

    async def shared(self, first):
        """Two scopes over one graph, everything admitted; the first is named ``first``."""
        second = "b" if first == "a" else "a"
        scopes = {}
        for name in (first, second):
            scopes[name] = Scope(NAMES, self.root / f"{name}.json")
            for member in NAMES:
                scopes[name].add(member)
        graph, snapshot = await graph_for(str(self.root), "shared", scopes[first], self.live)
        return scopes, graph, snapshot

    async def test_losing_one_library_in_one_scope_leaves_the_other_untouched(self):
        scopes, graph, snapshot = await self.shared("a")
        a, b = scopes["a"], scopes["b"]
        try:
            for _ in range(3):  # warm: the same questions under both scopes, several times
                for scope in (a, b):
                    aster, cedar = await self.both(scope, graph, snapshot)
                    self.assertEqual(
                        (aster["path"], cedar["path"]), (["Aster", "Birch"], ["Cedar", "Dahlia"])
                    )
            old, _ = await self.both(a, graph, snapshot)  # obtained while the access existed
            self.assertEqual(libraries_of(old), ["west", "east"])

            a.remove("east")

            for _ in range(5):  # alternating: each answer is the one of its own scope
                aster_a, cedar_a = await self.both(a, graph, snapshot)
                aster_b, cedar_b = await self.both(b, graph, snapshot)
                self.assertEqual((aster_a, cedar_a["path"]), (closed(["Aster"]), ["Cedar", "Dahlia"]))
                self.assertNotIn("Birch", str(aster_a))
                self.assertNotIn(self.live["east"][1].ref(1)["source_id"], str(aster_a))
                self.assertEqual(
                    (aster_b["path"], cedar_b["path"]), (["Aster", "Birch"], ["Cedar", "Dahlia"])
                )
            # The earlier result is unusable where the access is gone and usable where it is not.
            east_source = old["sources"][1]
            self.assertIsNone(verifier(a, self.live)(east_source))
            self.assertEqual(verifier(b, self.live)(east_source)["text"], self.live["east"][1].text)
        finally:
            await graph.finalize_storages()

    async def test_after_a_restart_of_each_scope(self):
        scopes, graph, snapshot = await self.shared("a")
        scopes["a"].remove("east")
        restarted_a = Scope(NAMES, self.root / "a.json")
        restarted_b = Scope(NAMES, self.root / "b.json")
        try:
            aster_a, cedar_a = await self.both(restarted_a, graph, snapshot)
            aster_b, cedar_b = await self.both(restarted_b, graph, snapshot)
            self.assertEqual((aster_a, cedar_a["path"]), (closed(["Aster"]), ["Cedar", "Dahlia"]))
            self.assertNotIn("Birch", str(aster_a) + str(cedar_a))
            self.assertEqual((aster_b["path"], cedar_b["path"]), (["Aster", "Birch"], ["Cedar", "Dahlia"]))
        finally:
            await graph.finalize_storages()

    async def test_on_a_graph_rebuilt_for_either_membership(self):
        scopes, _, _ = await self.shared("a")
        a, b = scopes["a"], scopes["b"]
        a.remove("east")
        for owner, name in ((a, "a"), (b, "b")):
            with self.subTest(rebuilt_for=name):
                rebuilt, fresh = await graph_for(str(self.root), "for-" + name, owner, self.live)
                try:
                    aster_a, cedar_a = await self.both(a, rebuilt, fresh)
                    aster_b, cedar_b = await self.both(b, rebuilt, fresh)
                    # a lost east: closed on either graph, and nothing of Birch reaches it.
                    self.assertEqual((aster_a, cedar_a["path"]), (closed(["Aster"]), ["Cedar", "Dahlia"]))
                    self.assertNotIn("Birch", str(aster_a))
                    # b still has east. A graph built without it simply has no Birch to return,
                    # which is a missing answer and not a leak; the full graph answers in full.
                    if name == "a":
                        self.assertEqual(aster_b, closed(["Aster"]))
                    else:
                        self.assertEqual(
                            (aster_b["path"], libraries_of(aster_b)), (["Aster", "Birch"], ["west", "east"])
                        )
                    self.assertEqual(
                        (cedar_a["path"], cedar_b["path"]), (["Cedar", "Dahlia"], ["Cedar", "Dahlia"])
                    )
                finally:
                    await rebuilt.finalize_storages()

    async def test_losing_the_only_support_of_one_relation_leaves_the_unrelated_one(self):
        scope = Scope(NAMES)
        for member in NAMES:
            scope.add(member)
        graph, snapshot = await graph_for(str(self.root), "support", scope, self.live)
        try:
            for lost, expected in (("east", closed(["Aster"])), ("west", closed([]))):
                with self.subTest(lost=lost):
                    held = scope.snapshot()
                    scope.remove(lost)  # each side of the relation is the only support of that side
                    aster, cedar = await self.both(scope, graph, snapshot)
                    self.assertEqual((aster, cedar["path"]), (expected, ["Cedar", "Dahlia"]))
                    self.assertNotIn("Birch", str(aster))
                    scope.add(lost)
                    self.assertEqual(scope.snapshot(), held)
                    self.assertEqual((await self.both(scope, graph, snapshot))[0]["path"], ["Aster", "Birch"])
        finally:
            await graph.finalize_storages()
