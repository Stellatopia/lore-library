"""Recheck the frozen synthetic inputs and the independent authored suite."""

import json
import unittest
from pathlib import Path

from impact_cases import run
from impact_entry import solve


class Delivery(unittest.TestCase):
    def test_authored(self):
        self.assertGreater(run(solve), 0)

    def test_frozen(self):
        tests = json.loads(Path(__file__).with_name("impact_vectors.json").read_text())
        self.assertEqual(len(tests), 39)

        def canonical(obj):
            return json.dumps(obj, sort_keys=True, allow_nan=False)

        for index, (case, expected) in enumerate(tests):
            with self.subTest(index=index):
                original = canonical(case)
                self.assertEqual(canonical(solve(case)), canonical(expected))
                self.assertEqual(canonical(case), original)
