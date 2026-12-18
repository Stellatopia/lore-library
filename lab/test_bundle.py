"""Exercise the whole-page check alongside the existing byte locator."""

import json
import unittest
from pathlib import Path

from verify_bundle import solve

from lore_library.locate import accept_parsed, digest


class Coverage(unittest.TestCase):
    def test_partial_parse_does_not_prove_document_coverage(self):
        pages = ["Revenue -1.00 USD", "Costs 98.20 kg"]
        claims = []
        for n, page in enumerate(pages, 1):
            raw = page.encode()
            result = accept_parsed(
                raw,
                declared_sha256=digest(raw),
                locator={"kind": "lines", "start_line": 1, "end_line": 1},
                claimed_text=page,
            )
            self.assertTrue(result["verified"])
            claims.append([n, result["text"]])
        self.assertEqual(solve([pages, claims[:1]]), "incomplete")
        self.assertEqual(solve([pages, claims[::-1]]), "verified")
        self.assertEqual(solve([pages, [[1, "Revenue 1.00 USD"]]]), "mismatch")
        self.assertEqual(solve([pages, [claims[0], [2, "Costs 98.20 g"]]]), "mismatch")
        for bad in [True, 1.0, 0, 3, "1", None, 1]:
            self.assertEqual(solve([pages, [claims[0], [bad, "other"]]]), "invalid")

    def test_frozen_cases(self):
        fixtures = json.loads(Path(__file__).with_name("page_cases.json").read_text())
        for data, expected in fixtures["verify_bundle"]:
            with self.subTest(data=data):
                self.assertEqual(solve(data), expected)
