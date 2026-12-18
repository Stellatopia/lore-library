"""MAC-DAY-1218 M14 (LL #60): the day of a question reaches the original and the whole-page fallback.

Real ``Source`` objects behind a synthetic resolver that answers the way a served resolve does:
the reference's identity, the original's four dates, status and the line's text. No database.
An original's identity is its library, its file name and its bytes, so two originals that differ
only by their dates are the same original: distinct originals here differ by their text.
"""

import unittest
from unittest.mock import Mock

from evidence import choose_ref
from membership import Source, day
from page import answer

LIBRARY = "00000000-0000-0000-0000-00000000aa14"
OTHER_LIBRARY = "00000000-0000-0000-0000-00000000bb14"
NAME = "guide.md"
IDENTITY = ("library_id", "source_id", "version", "content_sha256", "start_line", "end_line")
DATES = ("published", "ingested", "valid_from", "valid_until")


def fact(text):
    """Any line of a synthetic timetable supports the question."""
    return isinstance(text, str) and text.startswith("The ") and " ferry leaves at " in text


class Originals:
    """Originals keyed by their own identity; the resolver answers from the original."""

    def __init__(self):
        self.sources = {}
        self.revoked = set()
        self.seen = []

    def keep(self, marker, **dates):
        source = Source(LIBRARY, NAME, 1, f"The {marker} ferry leaves at 09:15.\n", **dates)
        self.sources[source.source_id] = source
        return source

    def resolver(self):
        def resolve(ref):
            self.seen.append(ref["source_id"])
            source = self.sources.get(ref["source_id"])
            if source is None or ref["source_id"] in self.revoked:
                return None
            line = ref["start_line"]
            return dict(
                source.ref(line),
                **source.dates(),
                status="resolved",
                content_hash_verified=True,
                text=source.text.splitlines()[line - 1],
            )

        return resolve


def hit(*refs):
    return {"document": {"filename": "01-guide.md"}, "source_refs": list(refs)}


def page_of(*sources):
    return "".join(f"[[src:{s.source_id}#L1]]\n" for s in sources)


def catalog_of(*sources):
    return {s.source_id: {"version": 1, "sha256": s.ref(1)["content_sha256"]} for s in sources}


class DefaultMode(unittest.TestCase):
    """Without a day nothing changes."""

    def setUp(self):
        self.originals = Originals()
        self.source = self.originals.keep("west")
        self.ref = self.source.ref(1)

    def plain(self, _ref):
        return dict(self.ref, status="resolved", content_hash_verified=True, text=self.source.text.strip())

    def test_the_candidate_itself_is_returned_with_nothing_added(self):
        found = choose_ref(LIBRARY, {"source_refs": [self.ref]}, [], self.plain, fact)
        self.assertIs(found, self.ref)
        self.assertEqual(set(found), set(IDENTITY) | {"filename"})
        dated = choose_ref(LIBRARY, {"source_refs": [self.ref]}, [], self.originals.resolver(), fact)
        self.assertIs(dated, self.ref)  # an answer that carries dates changes nothing either

    def test_an_answer_that_carries_no_dates_is_still_enough(self):
        self.assertIs(choose_ref(LIBRARY, {"source_refs": [self.ref]}, [], self.plain, fact), self.ref)
        found = answer(LIBRARY, hit(self.ref), Mock(), {}, self.plain, fact)
        self.assertEqual(found, {"path": "snippet", "reference": self.ref})


class QuestionDay(unittest.TestCase):
    def setUp(self):
        self.originals = Originals()

    def choose(self, refs, as_of, resolve=None):
        return choose_ref(
            LIBRARY, {"source_refs": list(refs)}, [], resolve or self.originals.resolver(), fact, as_of=as_of
        )

    def test_the_expired_candidate_ranked_first_is_skipped_and_the_next_one_chosen(self):
        expired = self.originals.keep("old", valid_until="4023-06-01")
        current = self.originals.keep("new", valid_from="4023-06-01")
        found = self.choose([expired.ref(1), current.ref(1)], "4023-07-01")
        self.assertEqual(found["source_id"], current.source_id)
        self.assertEqual((found["valid_from"], found["valid_until"]), ("4023-06-01", None))
        self.assertEqual(self.originals.seen, [expired.source_id, current.source_id])
        self.assertIsNone(self.choose([expired.ref(1)], "4023-07-01"))

    def test_a_historical_hit_is_chosen_for_its_own_day(self):
        old = self.originals.keep("old", valid_until="4023-06-01")
        new = self.originals.keep("new", valid_from="4023-06-01")
        self.assertEqual(self.choose([old.ref(1), new.ref(1)], "4023-05-01")["source_id"], old.source_id)
        self.assertIsNone(self.choose([new.ref(1)], "4023-05-01"))

    def test_bounds_are_left_closed_and_right_open(self):
        source = self.originals.keep("west", valid_from="4023-06-01", valid_until="4023-09-01")
        for as_of, chosen in [
            ("4023-05-31", False),
            ("4023-06-01", True),
            ("4023-08-31", True),
            ("4023-09-01", False),
        ]:
            with self.subTest(as_of=as_of):
                self.assertEqual(self.choose([source.ref(1)], as_of) is not None, chosen)

    def test_an_unknown_bound_constrains_nothing(self):
        neither = self.originals.keep("neither")
        only_from = self.originals.keep("from", valid_from="4023-06-01")
        only_until = self.originals.keep("until", valid_until="4023-09-01")
        for source in (neither, only_from, only_until):
            self.assertIsNotNone(self.choose([source.ref(1)], "4023-07-01"))
        self.assertIsNone(self.choose([only_from.ref(1)], "4023-05-31"))
        self.assertIsNone(self.choose([only_until.ref(1)], "4023-09-01"))
        self.assertIsNotNone(self.choose([only_from.ref(1)], "9999-12-31"))
        self.assertIsNotNone(self.choose([only_until.ref(1)], "0001-01-01"))
        found = self.choose([neither.ref(1)], "0001-01-01")
        self.assertEqual({field: found[field] for field in DATES}, dict.fromkeys(DATES))

    def test_what_is_returned_is_the_identity_and_the_dates_of_the_resolving_side_only(self):
        source = self.originals.keep(
            "west",
            published="4023-03-10",
            ingested="4023-04-02",
            valid_from="4023-06-01",
            valid_until="4023-09-01",
        )
        candidate = dict(source.ref(1), note="written on the hit", valid_until="4999-12-31")
        seen = []

        def resolve(ref):
            seen.append(ref)
            return dict(
                source.ref(1),
                **source.dates(),
                status="resolved",
                content_hash_verified=True,
                text=source.text.strip(),
                debug="not returned",
            )

        found = choose_ref(LIBRARY, {"source_refs": [candidate]}, [], resolve, fact, as_of="4023-07-01")
        self.assertEqual(seen, [candidate])
        self.assertEqual(set(found), set(IDENTITY) | set(DATES))
        self.assertEqual(
            {field: found[field] for field in IDENTITY}, {field: source.ref(1)[field] for field in IDENTITY}
        )
        self.assertEqual({field: found[field] for field in DATES}, source.dates())
        self.assertEqual(found["valid_until"], "4023-09-01")  # the resolving side's, not the candidate's

    def test_dates_that_are_missing_damaged_or_inverted_make_a_candidate_unusable(self):
        source = self.originals.keep("west", valid_from="4023-06-01")
        candidate = source.ref(1)
        base = dict(candidate, status="resolved", content_hash_verified=True, text=source.text.strip())

        def make(dates):
            return lambda ref: dict(base, **dates)

        for dates in [
            {},
            {"valid_from": None},
            {"valid_until": None},
            {"valid_from": "4023-13-01", "valid_until": None},
            {"valid_from": None, "valid_until": "4023-02-29"},
            {"valid_from": "4023-6-1", "valid_until": None},
            {"valid_from": True, "valid_until": None},
            {"valid_from": 40230601, "valid_until": None},
            {"valid_from": "4023-09-01", "valid_until": "4023-06-01"},
            {"valid_from": "4023-06-01", "valid_until": "4023-06-01"},
            {"valid_from": None, "valid_until": None, "published": "not a day"},
        ]:
            with self.subTest(dates=dates):
                resolve = make(dates)
                self.assertIsNone(
                    choose_ref(LIBRARY, {"source_refs": [candidate]}, [], resolve, fact, as_of="4023-07-01")
                )
        # Without a day such answers are accepted, as before.
        self.assertIs(
            choose_ref(LIBRARY, {"source_refs": [candidate]}, [], lambda ref: dict(base), fact), candidate
        )

    def test_an_unusable_candidate_does_not_stop_the_search(self):
        broken = self.originals.keep("broken")
        whole = self.originals.keep("whole", valid_from="4023-06-01", valid_until="4023-09-01")
        inner = self.originals.resolver()

        def resolve(ref):
            answer_ = inner(ref)
            return (
                {k: v for k, v in answer_.items() if k != "valid_until"}
                if ref["source_id"] == broken.source_id
                else answer_
            )

        found = choose_ref(
            LIBRARY, {"source_refs": [broken.ref(1), whole.ref(1)]}, [], resolve, fact, as_of="4023-07-01"
        )
        self.assertEqual(found["source_id"], whole.source_id)

    def test_the_day_of_the_question_must_be_a_real_day_before_anything_is_read(self):
        source = self.originals.keep("west")
        read = Mock()
        for as_of in [
            "4023-13-01",
            "4023-02-29",
            "yesterday",
            "4023-7-1",
            40230701,
            "",
            True,
            " 4023-07-01",
            "4023-07-01T00:00",
        ]:
            with self.subTest(as_of=as_of):
                with self.assertRaises(ValueError):
                    answer(
                        LIBRARY, hit(source.ref(1)), read, {}, self.originals.resolver(), fact, as_of=as_of
                    )
                with self.assertRaises(ValueError):
                    self.choose([source.ref(1)], as_of)
        read.assert_not_called()
        self.assertEqual(self.originals.seen, [])  # nothing was resolved either

    def test_originals_with_one_file_name_are_told_apart_by_the_resolving_side(self):
        old = self.originals.keep("old", valid_until="4023-06-01")
        new = self.originals.keep("new", valid_from="4023-06-01")
        self.assertEqual((old.library, old.filename), (new.library, new.filename))
        self.assertNotEqual(old.source_id, new.source_id)
        self.assertEqual(self.choose([old.ref(1), new.ref(1)], "4023-08-01")["source_id"], new.source_id)
        self.assertEqual(self.choose([old.ref(1), new.ref(1)], "4023-01-01")["source_id"], old.source_id)

    def test_a_reference_of_another_library_is_never_resolved(self):
        source = self.originals.keep("west")
        self.assertIsNone(self.choose([dict(source.ref(1), library_id=OTHER_LIBRARY)], "4023-07-01"))
        self.assertEqual(self.originals.seen, [])

    def test_a_revoked_original_is_not_chosen_and_no_old_answer_comes_back(self):
        source = self.originals.keep("west", valid_until="4999-12-31")
        ref = source.ref(1)
        self.assertIsNotNone(self.choose([ref], "4023-07-01"))
        self.originals.revoked.add(source.source_id)
        self.assertIsNone(self.choose([ref], "4023-07-01"))
        self.assertIsNone(choose_ref(LIBRARY, {"source_refs": [ref]}, [], self.originals.resolver(), fact))

    def test_a_failing_resolver_stays_distinguishable(self):
        source = self.originals.keep("west")

        def down(_ref):
            raise OSError("synthetic outage")

        with self.assertRaises(OSError):
            choose_ref(LIBRARY, {"source_refs": [source.ref(1)]}, [], down, fact, as_of="4023-07-01")
        with self.assertRaises(OSError):
            answer(LIBRARY, hit(source.ref(1)), Mock(), {}, down, fact, as_of="4023-07-01")

    def test_the_page_fallback_is_under_the_same_restriction(self):
        expired = self.originals.keep("old", valid_until="4023-06-01")
        current = self.originals.keep("new", valid_from="4023-06-01", valid_until="4023-09-01")
        for as_of, path, chosen in [
            ("4023-05-01", "page", expired),
            ("4023-07-01", "page", current),
            ("4023-04-01", "page", expired),  # current not effective yet, expired still valid
            ("4023-10-01", "insufficient", None),  # neither covers that day
        ]:
            with self.subTest(as_of=as_of):
                read = Mock(return_value=page_of(expired, current))
                found = answer(
                    LIBRARY,
                    hit(),
                    read,
                    catalog_of(expired, current),
                    self.originals.resolver(),
                    fact,
                    as_of=as_of,
                )
                self.assertEqual(found["path"], path)
                self.assertEqual(
                    found["reference"] and found["reference"]["source_id"], chosen and chosen.source_id
                )
                self.assertEqual(read.call_count, 1)  # the day was checked first, then the page read once

    def test_a_snippet_that_does_not_cover_the_day_falls_back_to_the_page(self):
        expired = self.originals.keep("old", valid_until="4023-06-01")
        current = self.originals.keep("new", valid_from="4023-06-01")
        read = Mock(return_value=page_of(current))
        found = answer(
            LIBRARY,
            hit(expired.ref(1)),
            read,
            catalog_of(expired, current),
            self.originals.resolver(),
            fact,
            as_of="4023-07-01",
        )
        self.assertEqual((found["path"], found["reference"]["source_id"]), ("page", current.source_id))
        read.assert_called_once()

    def test_times_written_on_the_hit_or_on_the_page_are_not_believed(self):
        expired = self.originals.keep("old", valid_until="4023-06-01")
        forged = dict(expired.ref(1), valid_until="4999-12-31", valid_from=None, published="0001-01-01")
        self.assertIsNone(self.choose([forged], "4023-07-01"))  # the resolving side says it ended
        still = self.choose([forged], "4023-05-01")
        self.assertEqual(
            {field: still[field] for field in DATES}, expired.dates()
        )  # its own, not the forged ones
        found = answer(
            LIBRARY,
            hit(),
            lambda *_: page_of(expired),
            catalog_of(expired),
            self.originals.resolver(),
            fact,
            as_of="4023-07-01",
        )
        self.assertEqual(found, {"path": "insufficient", "reference": None})


class SharedDay(unittest.TestCase):
    def test_the_day_of_a_question_is_checked_the_way_an_original_checks_its_dates(self):
        for bad in [
            "4023-02-29",
            "4023-1-1",
            " 4023-01-01",
            None,
            5,
            "",
            "4023-01-01T00:00",
            True,
            "4024-04-31",
        ]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    day(bad)
                if bad is not None:
                    with self.assertRaises(ValueError):
                        Source(LIBRARY, NAME, 1, "text\n", valid_until=bad)
        self.assertEqual(day("4024-02-29").isoformat(), "4024-02-29")
