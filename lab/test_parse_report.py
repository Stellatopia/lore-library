"""Exercise the actual parser libraries with trusted, synthetic originals only."""

import json
import unittest
from hashlib import sha256
from pathlib import Path

import claim_set
import parse_record
from file_evidence import report
from test_office_evidence import book, pdf, word


class Reports(unittest.TestCase):
    def test_provenance(self):
        for kind, raw, claims in [
            ("docx", word(), [[["p", 1], "Quarterly report"], [["cell", 1, 1, 2], "-5.00 %"]]),
            ("xlsx", book(), [[["Current", "A2", "formula"], "=A1*2"], [["Current", "A3", "text"], "USD"]]),
            ("pdf", pdf(), [[None, [[1, "Sales -34 USD\n"], [2, "Margin -5.00 %\n"]]]]),
        ]:
            digest = sha256(raw).hexdigest()
            result = report(kind, raw, digest, claims)
            self.assertEqual(result["sha256"], digest)
            self.assertEqual(result["accepted"], len(claims))
            self.assertFalse(result["external"])
            self.assertIn("@", result["parser"])
            if kind == "xlsx":
                self.assertIn("formula_literal", result["warnings"])
            self.assertEqual(report(kind, raw, digest, claims + claims)["accepted"], 0)
            self.assertEqual(
                report(kind, raw, digest, claims[:-1] + [[claims[-1][0], "wrong"]])["accepted"], 0
            )
            self.assertEqual(report(kind, raw, "a" * 64, claims)["status"], "digest_mismatch")

    def test_damaged_file_is_not_a_verified_document(self):
        for kind in ("docx", "xlsx", "pdf"):
            raw = b"broken"
            result = report(kind, raw, sha256(raw).hexdigest(), [[None, []]])
            self.assertEqual(result, {"accepted": 0, "status": "invalid"})

    def test_vectors(self):
        v = json.loads(Path(__file__).with_name("report_vectors.json").read_text())
        for mod in (claim_set, parse_record):
            for x, y in v[mod.__name__]:
                self.assertEqual(mod.solve(x), y)
