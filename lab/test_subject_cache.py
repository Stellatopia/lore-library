import json
import unittest
from pathlib import Path

import cache_basis
import current_basis
import impact_tally
from subject_cache import evaluate
from test_evidence_gaps import REPORTS, rule_library


class SubjectCache(unittest.TestCase):
    def setUp(self):
        a, b, self.resolve = rule_library()
        self.sources = {
            name: dict(ref=s.ref(3), window={}, readers=["owner", "peer"], excluded=[], removed=False)
            for name, s in (("a", a), ("b", b))
        }
        self.sources["b"]["window"] = {"until": "4024-01-01"}
        self.links = {
            "wiki": ["a", "b"],
            "summary": ["wiki"],
            "edge": ["summary", "b"],
            "analysis": ["edge"],
            "other": ["a"],
        }
        self.kinds = {k: k if k != "other" else "wiki" for k in self.links}

    def check(self, actor="owner", as_of="4023-10-01", cache=None):
        return evaluate(
            REPORTS,
            self.sources,
            self.links,
            self.kinds,
            self.resolve,
            subject=actor,
            as_of=as_of,
            cached=cache,
        )

    def test_stale_across_restart(self):
        before = self.check()
        key = json.loads(json.dumps(before["eligible"]["analysis"]))
        self.assertEqual(self.check(cache=key)["hits"], ["analysis"])
        self.assertFalse(self.check("peer", cache=key)["hits"])
        self.sources["b"]["excluded"].append("owner")
        result = self.check(cache=key)
        self.assertFalse(result["hits"])
        self.assertEqual(list(result["eligible"]), ["other"])
        self.assertEqual(result["impact"], dict(wiki=1, analysis=1, summary=1, edge=1, pending=4, restored=0))
        self.assertIn("analysis", self.check("peer")["eligible"])
        self.sources["b"]["excluded"] = []
        self.assertFalse(self.check(as_of="4024-01-01", cache=key)["hits"])
        self.assertEqual(self.check(cache=key)["hits"], ["analysis"])
        self.sources["b"]["removed"] = True
        self.assertNotIn("analysis", self.check("peer")["eligible"])
        self.assertFalse(self.check(cache=key)["hits"])

    def test_service_fault_and_tampering(self):
        old = self.check()["eligible"]["analysis"]

        def unavailable(_):
            raise TimeoutError("private")

        live = self.resolve
        self.resolve = unavailable
        failed = self.check(cache=old)
        self.assertTrue(failed["unavailable"])
        self.assertFalse(failed["hits"])
        self.assertNotIn("private", repr(failed))
        self.resolve = live
        old["basis"][0][1] = "a" * 64
        self.assertFalse(self.check(cache=old)["hits"])
        self.links["wiki"] = ["missing"]
        self.assertNotIn("analysis", self.check()["eligible"])
        self.links["wiki"] = ["analysis"]
        self.assertNotIn("analysis", self.check()["eligible"])

    def test_vectors(self):
        vectors = json.loads(Path(__file__).with_name("subject_vectors.json").read_text())
        for module in (cache_basis, current_basis, impact_tally):
            for x, y in vectors[module.__name__]:
                self.assertEqual(module.solve(x), y)

    def test_same_leaf_changed_derivation_and_no_probe_of_restricted_original(self):
        key = self.check()["eligible"]["analysis"]
        self.links["analysis"] = ["wiki"]
        self.assertFalse(self.check(cache=key)["hits"])
        self.sources["a"]["readers"] = ["peer"]
        live = self.resolve

        def guarded(ref):
            self.assertNotEqual(ref["source_id"], self.sources["a"]["ref"]["source_id"])
            return live(ref)

        self.resolve = guarded
        self.assertFalse(self.check(cache=key)["eligible"])
