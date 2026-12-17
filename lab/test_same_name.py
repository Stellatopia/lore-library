"""LL #60: two originals with one file name in one library stay two sources.

Runs the candidate's own ``Source`` identity, ``evidence.locate`` and ``page.answer``. The
resolver is the test double of ``test_evidence_integration``. Synthetic data only.
"""

import unittest
from uuid import NAMESPACE_URL, uuid5

from evidence import locate
from membership import Scope, Source
from page import answer
from test_evidence_integration import EAST, Library, first, mentioning

NORTH = "00000000-0000-0000-0000-00000000dd04"
NAME = "guide.md"
KITE, LANTERN = "纸鸢展在哪个场地？", "灯展在哪个场地？"


def originals():
    first_upload = Source(NORTH, NAME, 1, "项目清单\n纸鸢展的场地编号是 H72。\n")
    second_upload = Source(NORTH, NAME, 1, "项目清单\n灯展的场地编号是 A17。\n开放日为周六。")
    return first_upload, second_upload


class SameName(unittest.TestCase):
    def setUp(self):
        self.kite, self.lantern = originals()
        self.service = Library()
        self.scope = Scope([NORTH, EAST])
        self.scope.add(NORTH)
        self.scope.add(EAST)
        for source in (self.kite, self.lantern):
            self.service.originals[source.ref(1)["source_id"]] = source
        self.resolve = self.service.resolver(self.scope, [])
        self.meta = {
            s.ref(1)["source_id"]: {"version": 1, "sha256": s.ref(1)["content_sha256"]}
            for s in (self.kite, self.lantern)
        }

    def test_one_file_name_twice_in_one_library_is_two_sources(self):
        self.assertEqual(self.kite.filename, self.lantern.filename)
        self.assertNotEqual(self.kite.ref(1)["source_id"], self.lantern.ref(1)["source_id"])
        self.assertEqual(len(self.service.originals), 2)  # the second upload did not replace the first

    def test_identity_is_name_and_content_not_the_revision_number(self):
        self.assertEqual(
            Source(NORTH, NAME, 1, self.kite.text).ref(1)["source_id"], self.kite.ref(1)["source_id"]
        )  # the same original again
        self.assertEqual(
            Source(NORTH, NAME, 7, self.kite.text).ref(1)["source_id"], self.kite.ref(1)["source_id"]
        )  # a revision of the same text keeps its identity
        self.assertNotEqual(
            Source(NORTH, "other.md", 1, self.kite.text).ref(1)["source_id"], self.kite.ref(1)["source_id"]
        )
        self.assertNotEqual(
            Source(EAST, NAME, 1, self.kite.text).ref(1)["source_id"], self.kite.ref(1)["source_id"]
        )
        # Identity is not validity: a reference with another revision number does not verify.
        self.assertIsNone(first(NORTH, [dict(self.kite.ref(2), version=2)], self.resolve, mentioning("H72")))
        self.assertIsNone(
            first(NORTH, [dict(self.kite.ref(2), content_sha256="0" * 64)], self.resolve, mentioning("H72"))
        )

    def test_the_lab_identity_changed_from_name_only(self):
        """Compatibility evidence: an identifier computed before this change no longer matches."""
        legacy_namespace = uuid5(NAMESPACE_URL, "membership.py/Source")
        legacy = str(uuid5(legacy_namespace, f"{NORTH}\0{NAME}"))
        self.assertNotIn(legacy, {self.kite.ref(1)["source_id"], self.lantern.ref(1)["source_id"]})
        self.assertEqual(
            legacy, str(uuid5(legacy_namespace, f"{NORTH}\0{NAME}"))
        )  # deterministic: both uploads used to share this one identifier

    def test_each_question_returns_to_its_own_original_line(self):
        docs = dict(self.service.originals)
        found = locate(KITE, NORTH, docs, [self.lantern.ref(2), self.kite.ref(2)], [])
        self.assertEqual(
            (found[0], found[1], found[2]["source_id"]), ("snippet", "H72", self.kite.ref(1)["source_id"])
        )
        found = locate(LANTERN, NORTH, docs, [self.kite.ref(2), self.lantern.ref(2)], [])
        self.assertEqual(
            (found[0], found[1], found[2]["source_id"]), ("snippet", "A17", self.lantern.ref(1)["source_id"])
        )

    def test_a_page_naming_both_resolves_each_citation_to_its_own_original(self):
        kite_id, lantern_id = self.kite.ref(1)["source_id"], self.lantern.ref(1)["source_id"]
        page = f"# Plan\nKite venue: H72. [[src:{kite_id}#L2]]\nLantern venue: A17. [[src:{lantern_id}#L2]]\n"
        hit = {"document": {"filename": "01-plan.md"}}
        for fragment, expected in [("H72", kite_id), ("A17", lantern_id)]:
            with self.subTest(fragment=fragment):
                found = answer(
                    NORTH, hit, lambda *_: page, dict(self.meta), self.resolve, mentioning(fragment)
                )
                self.assertEqual(
                    (found["path"], found["reference"]["source_id"], found["reference"]["start_line"]),
                    ("page", expected, 2),
                )

    def test_repeated_reads_return_the_same_line_every_time(self):
        reference = self.lantern.ref(3)
        results = [self.resolve(dict(reference)) for _ in range(3)]
        self.assertEqual(results[0]["text"], "开放日为周六。")
        self.assertTrue(all(r == results[0] for r in results))
        self.assertTrue(results[0]["source_id"] == self.lantern.ref(1)["source_id"])

    def test_withdrawing_one_leaves_the_other_usable(self):
        docs = dict(self.service.originals)
        docs.pop(self.kite.ref(1)["source_id"])
        self.assertEqual(locate(KITE, NORTH, docs, [self.kite.ref(2)], []), ("insufficient", None, None))
        found = locate(LANTERN, NORTH, docs, [self.lantern.ref(2)], [])
        self.assertEqual((found[0], found[1]), ("snippet", "A17"))
        self.assertEqual(self.resolve(self.lantern.ref(2))["text"], "灯展的场地编号是 A17。")

    def test_the_same_file_name_in_another_library_is_still_separate(self):
        abroad = Source(EAST, NAME, 1, "项目清单\n纸鸢展的场地编号是 C09。\n")
        self.service.originals[abroad.ref(1)["source_id"]] = abroad
        docs = dict(self.service.originals)
        found = locate(KITE, NORTH, docs, [abroad.ref(2)], [])
        self.assertEqual(found, ("insufficient", None, None))  # east's reference is never resolved for north
        east_docs = {abroad.ref(1)["source_id"]: abroad}
        self.assertEqual(locate(KITE, EAST, east_docs, [abroad.ref(2)], [])[1], "C09")
