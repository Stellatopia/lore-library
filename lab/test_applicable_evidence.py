"""Select on applicability, then require the matching verified reference."""

import json
import unittest
from pathlib import Path

from affected_items import solve as affected
from select_rule import solve as select
from test_evidence_gaps import REPORTS, mentioning, rule_library
from test_evidence_integration import first


class Applicability(unittest.TestCase):
    def test_order_does_not_determine_applicability(self):
        a, b, resolve = rule_library()
        refs = {"A": a.ref(3), "B": b.ref(3)}
        for day, member, hidden, expected in (
            ("4023-06-01", True, False, "B"),
            ("4023-05-31", True, False, "A"),
            ("4023-06-01", False, False, "A"),
            ("4023-06-01", None, False, "clarify"),
            ("4023-06-01", True, True, "A"),
            ("4022-12-31", True, False, "none"),
            ("4023-02-29", True, False, "invalid"),
        ):
            with self.subTest(day=day, member=member, hidden=hidden):
                selected = select(
                    dict(
                        at=day,
                        condition=member,
                        withdrawn=hidden,
                        general={"from": "4023-01-01"},
                        exception={"from": "4023-06-01"},
                    )
                )
                self.assertEqual(selected, expected)
                for order in ("AB", "BA"):
                    found = first(
                        REPORTS, [refs[k] for k in order if k == selected], resolve, mentioning("book")
                    )
                    self.assertEqual(found, refs.get(expected))

    def test_membership_and_dependent_results_are_not_cached(self):
        graph = {"wiki": ["a", "b"], "summary": ["wiki"], "report": ["summary"], "peer": ["c"]}
        visible = ["report", "peer", "wiki"]
        self.assertEqual(affected([graph, ["a"], visible]), {"review": ["report", "wiki"], "keep": ["peer"]})
        self.assertEqual(affected([graph, [], visible]), {"review": [], "keep": sorted(visible)})
        self.assertEqual(affected([graph, ["b"], ["report"]]), {"review": ["report"], "keep": []})

    def test_frozen_cases(self):
        fixtures = json.loads(Path(__file__).with_name("day_cases.json").read_text())
        for data, expected in fixtures["select_rule"]:
            with self.subTest(data=data):
                self.assertEqual(select(data), expected)
        for data, expected in fixtures["affected_items"]:
            with self.subTest(data=data):
                self.assertEqual(affected(data), expected)
