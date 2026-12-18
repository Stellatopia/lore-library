"""MAC-DAY-1218 M13 (LL #60): the dates of an original are kept apart from its identity.

``lab/test_evidence_gaps.py::SourceDates::test_a_source_can_record_dates_and_an_unknown_date`` is
the baseline case and is run with this file. These tests add the rest. Synthetic data only.
"""

import unittest
from dataclasses import replace

from lab.membership import Scope, Source

LIBRARY = "00000000-0000-0000-0000-00000000ee13"
NAME = "report.md"
TEXT = "# Year 9 (synthetic)\nRevenue was -1,234.50 thousand.\n"
OTHER = "# Year 9, corrected (synthetic)\nRevenue was -1,235.00 thousand.\n"
DATES = ("published", "ingested", "valid_from", "valid_until")


class Dates(unittest.TestCase):
    def test_four_optional_dates_default_to_unknown(self):
        bare = Source(LIBRARY, NAME, 1, TEXT)
        view = bare.dates()
        for field in DATES:
            self.assertIsNone(view[field])
        before = Source(LIBRARY, NAME, 1, TEXT)  # the four positional arguments still work
        self.assertEqual(before, bare)

    def test_every_combination_of_the_four_dates_is_accepted_as_keywords(self):
        full = Source(
            LIBRARY,
            NAME,
            1,
            TEXT,
            published="4023-03-10",
            ingested="4023-04-02",
            valid_from="4023-06-01",
            valid_until="4023-09-01",
        )
        self.assertEqual(
            tuple(full.dates()[field] for field in DATES),
            ("4023-03-10", "4023-04-02", "4023-06-01", "4023-09-01"),
        )
        only = Source(LIBRARY, NAME, 1, TEXT, ingested="4023-04-02")
        self.assertEqual(tuple(only.dates()[field] for field in DATES), (None, "4023-04-02", None, None))

    def test_a_reference_names_where_the_original_is_and_carries_no_date(self):
        # A reference is what the citation paths build and compare field by field. The dates are
        # a separate view: an existing test compares a page's reference with a reference of the
        # original, and that must keep holding.
        dated = Source(LIBRARY, NAME, 3, TEXT, published="4023-03-10", valid_until="4023-09-01")
        ref = dated.ref(2)
        self.assertEqual(
            set(ref),
            {"library_id", "filename", "version", "content_sha256", "start_line", "end_line", "source_id"},
        )
        self.assertEqual(
            {key: ref[key] for key in ("library_id", "filename", "version", "start_line", "end_line")},
            {"library_id": LIBRARY, "filename": NAME, "version": 3, "start_line": 2, "end_line": 2},
        )
        self.assertEqual(len(ref["content_sha256"]), 64)
        self.assertEqual(len(ref["source_id"]), 36)
        self.assertEqual(dated.ref(2), Source(LIBRARY, NAME, 3, TEXT).ref(2))

    def test_the_date_view_is_separate_from_the_reference(self):
        dated = Source(
            LIBRARY,
            NAME,
            1,
            TEXT,
            published="4023-03-10",
            ingested="4023-04-02",
            valid_from="4023-06-01",
            valid_until="4023-09-01",
        )
        self.assertEqual(
            dated.dates(),
            {
                "published": "4023-03-10",
                "ingested": "4023-04-02",
                "valid_from": "4023-06-01",
                "valid_until": "4023-09-01",
            },
        )
        self.assertEqual(set(dated.dates()), set(DATES))
        self.assertEqual(
            Source(LIBRARY, NAME, 1, TEXT).dates(),
            {"published": None, "ingested": None, "valid_from": None, "valid_until": None},
        )
        view = dated.dates()
        view["published"] = "9999-01-01"
        self.assertEqual(dated.dates()["published"], "4023-03-10")  # a copy, not the original's state
        with self.assertRaises(KeyError):
            dated.ref(2)["published"]

    def test_identity_does_not_depend_on_dates_or_on_the_technical_version(self):
        bare = Source(LIBRARY, NAME, 1, TEXT)
        dated = Source(
            LIBRARY,
            NAME,
            1,
            TEXT,
            published="4023-03-10",
            ingested="4023-04-02",
            valid_from="4023-06-01",
            valid_until="4023-09-01",
        )
        revised = Source(LIBRARY, NAME, 7, TEXT)
        for other in (dated, revised):
            self.assertEqual(bare.source_id, other.source_id)
            self.assertEqual(bare.ref(2)["content_sha256"], other.ref(2)["content_sha256"])
        self.assertNotEqual(bare.source_id, Source(LIBRARY, NAME, 1, OTHER).source_id)
        self.assertNotEqual(bare.source_id, Source(LIBRARY, "other.md", 1, TEXT).source_id)

    def test_the_same_name_with_other_content_is_another_original_and_nothing_is_overridden(self):
        first = Source(LIBRARY, NAME, 1, TEXT, published="4023-03-10")
        later = Source(LIBRARY, NAME, 1, OTHER, published="4023-04-02", ingested="4023-04-03")
        self.assertNotEqual(first.source_id, later.source_id)
        originals = {first.source_id: first, later.source_id: later}
        self.assertEqual(len(originals), 2)
        self.assertEqual(
            originals[first.source_id].dates()["published"], "4023-03-10"
        )  # the earlier one is intact
        # The dates are data of each original: nothing here says that the later one ends the earlier.
        self.assertTrue(first.applies_on("4023-05-01"))
        self.assertTrue(later.applies_on("4023-05-01"))

    def test_a_revision_is_not_validity(self):
        dated = Source(LIBRARY, NAME, 1, TEXT, valid_until="4023-06-01")
        same_text_other_version = Source(LIBRARY, NAME, 2, TEXT)
        self.assertTrue(dated.applies_on("4023-05-31"))
        self.assertFalse(dated.applies_on("4023-06-01"))
        self.assertTrue(same_text_other_version.applies_on("4023-06-01"))  # it has no stated validity

    def test_applies_on_is_left_closed_and_right_open_by_the_stated_validity_only(self):
        source = Source(
            LIBRARY,
            NAME,
            1,
            TEXT,
            valid_from="4023-06-01",
            valid_until="4023-09-01",
            published="4023-01-01",
            ingested="4023-08-15",
        )
        for day, expected in [
            ("4023-05-31", False),  # before it is effective
            ("4023-06-01", True),  # effective from this day on
            ("4023-08-15", True),
            ("4023-08-31", True),
            ("4023-09-01", False),  # expired on this day
            ("4024-01-01", False),  # a historical question asked later does not revive it
        ]:
            with self.subTest(day=day):
                self.assertIs(source.applies_on(day), expected)

    def test_an_unknown_bound_constrains_nothing(self):
        neither = Source(LIBRARY, NAME, 1, TEXT)
        for day in ("0001-01-01", "4023-06-01", "9999-12-31"):
            self.assertTrue(neither.applies_on(day))
        only_from = Source(LIBRARY, NAME, 1, TEXT, valid_from="4023-06-01")
        self.assertEqual(
            (only_from.applies_on("4023-06-01"), only_from.applies_on("4023-05-31")), (True, False)
        )
        self.assertTrue(only_from.applies_on("9999-12-31"))
        only_until = Source(LIBRARY, NAME, 1, TEXT, valid_until="4023-09-01")
        self.assertEqual(
            (only_until.applies_on("0001-01-01"), only_until.applies_on("4023-09-01")), (True, False)
        )
        # Publication and ingestion dates are facts about the original, not a validity.
        facts = Source(LIBRARY, NAME, 1, TEXT, published="4023-03-10", ingested="4023-04-02")
        self.assertEqual(
            (facts.applies_on("4023-01-01"), facts.applies_on("4023-04-01"), facts.applies_on("4024-01-01")),
            (True, True, True),
        )

    def test_leap_years_and_real_dates(self):
        leap = Source(LIBRARY, NAME, 1, TEXT, valid_from="4024-02-29", valid_until="4025-02-28")
        self.assertEqual((leap.applies_on("4024-02-29"), leap.applies_on("4025-02-28")), (True, False))
        self.assertTrue(leap.applies_on("4024-02-28") is False)
        for bad in ["4023-02-29", "4024-04-31", "4024-00-10", "4024-13-01", "4024-01-00", "4024-01-32"]:
            with self.subTest(day=bad):
                with self.assertRaises(ValueError):
                    leap.applies_on(bad)
                with self.assertRaises(ValueError):
                    Source(LIBRARY, NAME, 1, TEXT, valid_until=bad)

    def test_a_date_that_is_not_yyyy_mm_dd_is_refused_for_every_field(self):
        for field in DATES:
            for bad in [
                "4023-3-10",
                "403-03-10",
                "40230310",
                " 4023-03-10",
                "4023-03-10 ",
                "4023-03-10T00:00",
                "10-03-4023",
                "4023/03/10",
                "",
                40230310,
                True,
                "unknown",
            ]:
                with self.subTest(field=field, value=bad):
                    with self.assertRaises(ValueError):
                        Source(LIBRARY, NAME, 1, TEXT, **{field: bad})

    def test_both_bounds_must_be_in_order(self):
        one_day = Source(LIBRARY, NAME, 1, TEXT, valid_from="4023-06-01", valid_until="4023-06-02")
        self.assertEqual((one_day.applies_on("4023-06-01"), one_day.applies_on("4023-06-02")), (True, False))
        for until in ["4023-06-01", "4023-05-31"]:
            with self.subTest(valid_until=until):
                with self.assertRaises(ValueError):
                    Source(LIBRARY, NAME, 1, TEXT, valid_from="4023-06-01", valid_until=until)

    def test_publication_and_ingestion_may_be_in_either_order(self):
        later_ingested = Source(LIBRARY, NAME, 1, TEXT, published="4023-03-10", ingested="4023-03-12")
        earlier_ingested = Source(LIBRARY, NAME, 1, TEXT, published="4023-03-10", ingested="4023-03-08")
        for source in (later_ingested, earlier_ingested):
            self.assertEqual(
                (source.dates()["published"], source.dates()["ingested"]), ("4023-03-10", source.ingested)
            )
            self.assertTrue(source.applies_on("4023-03-09"))

    def test_a_historical_question_is_answered_by_its_own_day(self):
        source = Source(LIBRARY, NAME, 1, TEXT, valid_from="4023-06-01", valid_until="4023-09-01")
        asked = {"4023-07-01": True, "4023-04-01": False, "4023-10-01": False}
        self.assertEqual({day: source.applies_on(day) for day in asked}, asked)
        with self.assertRaises(ValueError):
            source.applies_on("not a day")
        self.assertIs(source.applies_on("4023-07-01"), True)  # asking does not change the original

    def test_dates_do_not_change_how_a_scope_or_a_graph_sees_the_original(self):
        scope = Scope([LIBRARY])
        scope.add(LIBRARY)
        self.assertTrue(scope.allows(LIBRARY))
        dated = Source(LIBRARY, NAME, 1, TEXT, published="4023-03-10")
        self.assertEqual(replace(dated, published="4024-01-01").source_id, dated.source_id)
        self.assertNotEqual(replace(dated, published="4024-01-01"), dated)
