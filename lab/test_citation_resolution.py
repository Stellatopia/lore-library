"""Use actual synthetic source references and verified line ranges."""

import unittest

from citation_entry import solve
from test_evidence_gaps import rule_library


class Decisions(unittest.TestCase):
    def test_exception_requires_its_own_verified_support(self):
        a, b, resolve = rule_library()

        def read(source, start):
            ref = source.ref(3)
            record = resolve(ref)
            return {
                "id": ref["source_id"],
                "readers": ["user"],
                "excluded": [],
                "available": True,
                "verified": record["status"] == "resolved" and record["content_hash_verified"],
                "removed": False,
                "window": {"from": start},
                "line": [ref["start_line"], ref["end_line"]],
            }

        doc = {
            "actor": "user",
            "at": "4023-06-01",
            "condition": True,
            "A": read(a, "4023-01-01"),
            "B": read(b, "4023-06-01"),
        }
        self.assertEqual(solve(doc), {"decision": "B", "refs": [[doc[k]["id"], 3, 3] for k in ("A", "B")]})
        self.assertEqual(solve(doc | {"at": "4023-05-31"})["decision"], "A")
        self.assertEqual(solve(doc | {"condition": None}), {"decision": "clarify", "refs": []})
        for cause, why in [
            ({"available": False}, "unavailable"),
            ({"verified": False}, "insufficient"),
            ({"excluded": ["user"]}, "insufficient"),
        ]:
            self.assertEqual(solve(doc | {"B": doc["B"] | cause}), {"decision": why, "refs": []})
