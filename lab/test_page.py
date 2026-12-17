import unittest

from page import answer
from test_mac_acceptance import LIBRARY, ref, result, supports


def resolve(candidate):
    return result(candidate) if candidate == ref(1) else result(candidate, text="irrelevant")


class Page(unittest.TestCase):
    def test_lazy(self):
        item = ref(1)
        self.assertEqual(
            answer(LIBRARY, {"source_refs": [ref(2), item]}, None, None, resolve, supports)["path"], "snippet"
        )

    def test_only_same_library(self):
        item = ref(1)
        calls = []

        def read(lib, filename):
            calls.append((lib, filename))
            return "[[src:" + ref(2)["source_id"] + "#L4-L5]]\n[[src:" + item["source_id"] + "#L4-L5]]"

        hit = {"document": {"filename": "01-a.md"}}
        meta = {item["source_id"]: {"version": 1, "sha256": item["content_sha256"]}}
        meta[ref(2)["source_id"]] = meta[item["source_id"]]
        self.assertEqual(answer(LIBRARY, hit, read, meta, resolve, supports)["reference"], item)
        self.assertEqual(calls, [(LIBRARY, "01-a.md")])
