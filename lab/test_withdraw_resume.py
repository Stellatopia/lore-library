"""Replay the node's regression examples and the frozen Lead suite."""

import json
import unittest
from pathlib import Path

from withdraw_cases import run
from withdraw_resume import solve


class Delivery(unittest.TestCase):
    def test_authored(self):
        self.assertGreaterEqual(run(solve), 4)

    def test_frozen(self):
        for index, (case, expected) in enumerate(
            json.loads(Path(__file__).with_name("restart_vectors.json").read_text())
        ):
            with self.subTest(index=index):
                before = json.dumps(case, sort_keys=True)
                self.assertEqual(solve(case), expected)
                self.assertEqual(json.dumps(case, sort_keys=True), before)
