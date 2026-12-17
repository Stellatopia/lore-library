"""LL #60: behaviour the PR #56 candidate does not have yet. Every test here FAILS on e01936b2.

This is the reproducible failure evidence for the missing interfaces of #60. Each test states the
rule the issue requires and the assertion that does not hold. The file is kept out of
``tests/test_lab.py`` so that the candidate suite stays green for what it does cover. Run it
explicitly and read the failures; a zero exit would mean an interface has arrived:

    PYTHONPATH=.:lab python -m pytest -q -p no:cacheprovider lab/test_evidence_gaps.py

When an interface is added, move the matching test into ``test_evidence_integration.py`` unchanged.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evidence import choose_ref
from membership import Scope, Source
from page import answer
from test_evidence_integration import EAST, REPORTS, WEST, Library, first, mentioning, text

# Both booking fixtures state their rule on line 3.
RULE_LINE = EXCEPTION_LINE = 3


def rule_library():
    """Rule A (general) and exception B, imported as two independent originals of one library."""
    service = Library()
    scope = Scope([REPORTS])
    scope.add(REPORTS)
    rule = service.upload(REPORTS, "rule-a.md", text("rule-a.md"))
    exception = service.upload(REPORTS, "exception-b.md", text("exception-b.md"))
    for source in (rule, exception):
        if "book" not in source.text.splitlines()[RULE_LINE - 1].lower():
            raise AssertionError("fixture layout changed")
    return rule, exception, service.resolver(scope, [])


class ConditionalException(unittest.TestCase):
    """#60 step 2: a general rule A and an independent exception B, answered by applicability."""

    def test_an_applicable_exception_is_the_basis_not_the_general_rule(self):
        rule, exception, resolve = rule_library()
        rule_ref, exception_ref = rule.ref(RULE_LINE), exception.ref(EXCEPTION_LINE)
        for _document, reference in [(rule, rule_ref), (exception, exception_ref)]:
            self.assertEqual(resolve(reference)["status"], "resolved")  # both lines verify
        # The case "a season-pass holder asks on 4023-08-01" satisfies B's condition, so B is the
        # applicable basis. A is listed first, as a search may well rank it.
        found = first(REPORTS, [rule_ref, exception_ref], resolve, mentioning("book"))
        self.assertEqual(found, exception_ref, "selection followed list order, not the condition")

    def test_condition_missing_not_met_and_not_yet_effective_are_decided(self):
        rule, exception, resolve = rule_library()
        rule_ref, exception_ref = rule.ref(RULE_LINE), exception.ref(EXCEPTION_LINE)
        supports = mentioning("book")
        cases = [
            ("season pass holder asks on 4023-08-01: B applies", exception_ref),
            ("ordinary member asks on 4023-08-01: condition not met, A", rule_ref),
            ("membership unknown on 4023-08-01: condition missing, ask or state the limit", None),
            ("season pass holder asks on 4023-03-01: B is not effective yet, A", rule_ref),
        ]
        for case, expected in cases:
            with self.subTest(case=case):
                # B is listed first so that rank order is not what decides.
                found = choose_ref(REPORTS, {"source_refs": [exception_ref, rule_ref]}, [], resolve, supports)
                self.assertEqual(found, expected, "no interface carries the case into selection")


class SourceDates(unittest.TestCase):
    """#60 step 1: publication date, ingestion date, declared validity and an unknown date."""

    def test_a_source_can_record_dates_and_an_unknown_date(self):
        report = Source(REPORTS, "annual-report.md", 1, text("annual-report.md"), published="4023-03-10")
        self.assertEqual(report.ref(4)["published"], "4023-03-10")
        unknown = Source(REPORTS, "regulator-note.md", 1, text("regulator-note.md"), published=None)
        self.assertIsNone(unknown.ref(3)["published"])  # unknown stays unknown, never "now"

    def test_selection_accepts_the_time_of_the_question(self):
        import inspect

        for function in (choose_ref, answer):
            self.assertIn("as_of", inspect.signature(function).parameters)


class WithdrawalPersistence(unittest.TestCase):
    """#60 step 3: a removal must survive a failed save; a restart must not give access back."""

    def test_removed_library_stays_removed_after_a_failed_save_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "members.json"
            scope = Scope([WEST, EAST], state)
            scope.add(EAST)
            with mock.patch.object(Path, "replace", side_effect=OSError("synthetic storage failure")):
                with self.assertRaises(OSError):
                    scope.remove(EAST)
            self.assertFalse(scope.allows(EAST))  # effective at once in this process
            reopened = Scope([WEST, EAST], state)
            self.assertFalse(reopened.allows(EAST), "the saved list still admits the removed library")

    def test_a_saved_list_that_is_not_a_list_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "members.json"
            state.write_text(json.dumps({WEST: True}))  # an object, not the list the scope writes
            reopened = Scope([WEST, EAST], state)
            self.assertEqual(reopened.snapshot(), (), "keys of an object were read as admitted libraries")


class IdentityAndDerivatives(unittest.TestCase):
    """#60 steps 1, 4 and 5: same-name originals, and a derivative left without its source."""

    def test_same_filename_in_one_library_keeps_two_identities(self):
        service = Library()
        first_upload = service.upload(REPORTS, "guide.md", "The west ferry leaves at 09:15.")
        second_upload = Source(REPORTS, "guide.md", 1, "The east ferry leaves at 11:40.")
        self.assertNotEqual(
            first_upload.ref(1)["source_id"], second_upload.ref(1)["source_id"]
        )  # identity is the filename: the second upload would replace the first

    def test_page_left_without_its_source_is_reported_as_affected(self):
        service = Library()
        scope = Scope([WEST, EAST])
        scope.add(WEST)
        scope.add(EAST)
        east = service.upload(EAST, "harbor.md", text("harbor-east.md"))
        meta = {east.ref(1)["source_id"]: {"version": 1, "sha256": east.ref(1)["content_sha256"]}}
        page = f"# Analysis\nThe east ferry leaves at 11:40. [[src:{east.ref(1)['source_id']}#L2]]\n"
        hit = {"document": {"filename": "01-analysis.md"}}

        def read(*_):
            return page

        resolve = service.resolver(scope, [])
        before = answer(EAST, hit, read, dict(meta), resolve, mentioning("11:40"))
        scope.remove(EAST)
        found = answer(EAST, hit, read, dict(meta), resolve, mentioning("11:40"))
        self.assertEqual(before["path"], "page")
        self.assertEqual(found["path"], "insufficient")  # it no longer supports an answer
        self.assertIn("source_removed", json.dumps(found))  # and says why, so it can be reviewed
