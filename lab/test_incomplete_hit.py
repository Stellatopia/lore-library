"""A broken first hit must never conceal a later usable reference or leak a response."""

import unittest

from query import query
from test_query_cli import WEST, Fake


class IncompleteHit(unittest.TestCase):
    def test_later_hit_stays_usable(self):
        fake = Fake()
        fake.add_library(WEST, "amber", "signal")
        good = fake.hit(WEST, 2, [fake.ref(WEST)])
        for bad in [
            {"document": {}},
            {"document": {"filename": None}},
            {"document": {"filename": "01-note.md"}, "source_refs": None},
            {"document": {"filename": "../bad.md"}, "source_refs": [fake.ref(WEST)]},
        ]:
            with self.subTest(bad=bad):

                def request(path, data=None, text=False, bad=bad):
                    if path.endswith("/search"):
                        return {"hits": [bad, good]}
                    self.assertTrue(path.endswith("/resolve"))
                    return dict(fake.ref(WEST), status="resolved", content_hash_verified=True, text="amber")

                result = query(request, WEST, "beacon", lambda text: text == "amber")
                self.assertEqual(result["path"], "snippet")
                self.assertIs(result["reference"], good["source_refs"][0])
