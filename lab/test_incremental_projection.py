"""Withdrawal, per-reader access and verified rebuild at separate checkpoints."""

import unittest

from rebuild_entry import solve as restore
from recovery_entry import solve as project


class WithdrawalRecovery(unittest.TestCase):
    def test_repair_does_not_override_access(self):
        original = {
            "readers": ["a", "b"],
            "excluded": [],
            "removed": False,
            "applicable": True,
            "available": True,
        }
        graph = {"report": ["old"], "note": ["report", "replacement"], "control": ["replacement"]}
        state = {
            "revision": "graph-one",
            "actor": "a",
            "basis": {"old": original | {"removed": True}, "replacement": original},
            "links": graph,
            "budget": 1,
            "resume": None,
        }
        first = project(state)
        self.assertEqual(first["eligible"], ["control"])
        self.assertEqual(first["actions"], [[1, "note"]])
        second = project(state | {"resume": first["resume"]})
        self.assertEqual(second["actions"], [[2, "report"]])
        self.assertEqual(project(state | {"resume": second["resume"]})["actions"], [])
        changes = {
            "sources": list(state["basis"]),
            "removed": ["old"],
            "links": graph,
            "kinds": {"report": "wiki", "note": "summary", "control": "edge"},
            "updates": [["report", ["replacement"]]],
        }
        self.assertEqual(restore(changes)["pending"], ["note"])
        both = changes["updates"] + [["note", ["report"]]]
        rebuilt = restore(changes | {"updates": both})
        self.assertEqual(rebuilt["eligible"], sorted(graph))
        self.assertEqual(rebuilt["counts"]["restored"], 2)
        new = state | {
            "revision": "graph-two",
            "links": graph | dict(both),
            "basis": state["basis"] | {"replacement": original | {"excluded": ["a"]}},
        }
        self.assertEqual(project(new | {"resume": first["resume"]}), {"state": "stale"})
        self.assertEqual(project(new)["eligible"], [])
        self.assertEqual(project(new | {"actor": "b"})["eligible"], sorted(graph))
        self.assertEqual(project(new)["actions"], [])
