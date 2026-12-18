"""A restored dependency is necessary but insufficient to restore downstream evidence."""

import unittest

from dated_entry import solve


class DatedProjection(unittest.TestCase):
    def test_query_date_cannot_reverse_a_withdrawal(self):
        base = {
            "readers": ["a", "b"],
            "excluded": [],
            "removed": False,
            "available": True,
            "published": None,
            "ingested": "2026-12-18",
            "window": None,
        }
        valid = base | {"window": {"until": "2023-01-01"}}
        doc = {
            "actor": "a",
            "sources": {"prior": base | {"removed": True}, "replacement": valid, "other": base},
            "links": {"report": ["prior"], "conclusion": ["report", "other"], "control": ["other"]},
            "kinds": {"report": "wiki", "conclusion": "analysis", "control": "edge"},
            "updates": [["report", ["replacement"]]],
            "dates": ["2023-01-01", "2022-12-31", "2023-01-01"],
        }
        self.assertEqual(
            [row["eligible"] for row in solve(doc)], [["control"], ["control", "report"], ["control"]]
        )
        doc["updates"].append(["conclusion", ["other", "report"]])
        self.assertEqual(solve(doc)[1]["entered"], ["conclusion", "report"])
        doc["sources"]["replacement"] = valid | {"available": False, "excluded": ["a"]}
        self.assertFalse(any(row["incomplete"] for row in solve(doc)))
        self.assertEqual([row["incomplete"] for row in solve(doc | {"actor": "b"})], [False, True, False])
        doc["sources"]["replacement"] = valid | {"removed": True}
        self.assertEqual(solve(doc)[1]["eligible"], ["control"])
