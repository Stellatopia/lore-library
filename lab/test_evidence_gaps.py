"""LL #60 regressions. Bind the case explicitly and keep dates apart from bare identity."""

import json
import unittest

from evidence import choose_ref
from membership import Scope, Source
from page import answer
from test_evidence_integration import EAST, REPORTS, WEST, Library, mentioning, text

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
    lookup = service.resolver(scope, [])

    def resolve(ref):
        result = lookup(ref)
        if result and result["status"] == "resolved":
            source = service.originals[ref["source_id"]]
            result.update(source.dates())
            result["valid_from"] = source.text.splitlines()[1].removeprefix("Effective: ")
        return result

    return rule, exception, resolve


def roles(a, b, condition):
    return dict(general_id=a["source_id"], exception_id=b["source_id"], condition=condition)


def dated(ref, resolve):
    if ref is None:
        return None
    result = resolve(ref)
    return {
        k: result[k]
        for k in (
            "library_id",
            "source_id",
            "version",
            "content_sha256",
            "start_line",
            "end_line",
            "valid_from",
            "valid_until",
            "published",
            "ingested",
        )
    }


class ConditionalException(unittest.TestCase):
    """#60 step 2: a general rule A and an independent exception B, answered by applicability."""

    def test_an_applicable_exception_is_the_basis_not_the_general_rule(self):
        rule, exception, resolve = rule_library()
        rule_ref, exception_ref = rule.ref(RULE_LINE), exception.ref(EXCEPTION_LINE)
        for _document, reference in [(rule, rule_ref), (exception, exception_ref)]:
            self.assertEqual(resolve(reference)["status"], "resolved")  # both lines verify
        # The case "a season-pass holder asks on 4023-08-01" satisfies B's condition, so B is the
        # applicable basis. A is listed first, as a search may well rank it.
        found = choose_ref(
            REPORTS,
            {"source_refs": [rule_ref, exception_ref]},
            [],
            resolve,
            mentioning("book"),
            as_of="4023-08-01",
            rule_case=roles(rule_ref, exception_ref, True),
        )
        self.assertEqual(
            found, dated(exception_ref, resolve), "selection followed list order, not the condition"
        )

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
        inputs = [(True, "4023-08-01"), (False, "4023-08-01"), (None, "4023-08-01"), (True, "4023-03-01")]
        for (case, expected), (condition, asked) in zip(cases, inputs, strict=True):
            with self.subTest(case=case):
                # B is listed first so that rank order is not what decides.
                found = choose_ref(
                    REPORTS,
                    {"source_refs": [exception_ref, rule_ref]},
                    [],
                    resolve,
                    supports,
                    as_of=asked,
                    rule_case=roles(rule_ref, exception_ref, condition),
                )
                self.assertEqual(
                    found, dated(expected, resolve), "no interface carries the case into selection"
                )


class SourceDates(unittest.TestCase):
    """#60 step 1: publication date, ingestion date, declared validity and an unknown date."""

    def test_a_source_can_record_dates_and_an_unknown_date(self):
        report = Source(REPORTS, "annual-report.md", 1, text("annual-report.md"), published="4023-03-10")
        self.assertEqual(report.dated_ref(4)["published"], "4023-03-10")
        unknown = Source(REPORTS, "regulator-note.md", 1, text("regulator-note.md"), published=None)
        self.assertIsNone(unknown.dated_ref(3)["published"])  # unknown stays unknown, never "now"

    def test_selection_accepts_the_time_of_the_question(self):
        import inspect

        for function in (choose_ref, answer):
            self.assertIn("as_of", inspect.signature(function).parameters)


class IdentityAndDerivatives(unittest.TestCase):
    """#60 steps 1, 4 and 5: same-name originals, and a derivative left without its source."""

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

        lookup = service.resolver(scope, [])

        def resolve(ref):
            if not scope.allows(ref["library_id"]):
                return dict(ref, status="excluded")
            return lookup(ref)

        before = answer(EAST, hit, read, dict(meta), resolve, mentioning("11:40"))
        scope.remove(EAST)
        found = answer(EAST, hit, read, dict(meta), resolve, mentioning("11:40"))
        self.assertEqual(before["path"], "page")
        self.assertEqual(found["path"], "insufficient")  # it no longer supports an answer
        self.assertIn("source_removed", json.dumps(found))  # and says why, so it can be reviewed

        self.assertEqual(found["reason"], "source_removed_from_scope")
        self.assertIs(found["review_required"], True)
        for status, expected in [
            ("removed", "source_removed"),
            ("unavailable", "service_unavailable"),
            ("expired", None),
            ("unknown", None),
        ]:

            def result(ref, status=status):
                return dict(ref, status=status, private="never disclose")

            response = answer(EAST, hit, read, dict(meta), result, mentioning("11:40"))
            self.assertEqual(response.get("reason"), expected)
            self.assertNotIn("never disclose", json.dumps(response))
        for lookup in (lambda ref: None, lambda ref: dict(ref, status="removed", version=True)):
            self.assertEqual(
                answer(EAST, hit, read, meta, lookup, mentioning("11:40")),
                {"path": "insufficient", "reference": None},
            )

    def test_split_role_page_and_revoked_exception(self):
        a, b, resolve = rule_library()
        general, special = a.ref(3), b.ref(3)
        hit = {"document": {"filename": "01-analysis.md"}, "source_refs": [general]}
        page = f"# Rules\nSee [[src:{b.source_id}#L3]]\n"
        meta = {b.source_id: dict(version=1, sha256=special["content_sha256"])}

        def query(lookup):
            return answer(
                REPORTS,
                hit,
                lambda *_: page,
                meta,
                lookup,
                mentioning("book"),
                as_of="4023-08-01",
                rule_case=roles(general, special, True),
            )

        self.assertEqual(query(resolve), {"path": "page", "reference": dated(special, resolve)})
        hidden = query(
            lambda ref: dict(ref, status="removed") if ref["source_id"] == b.source_id else resolve(ref)
        )
        self.assertEqual(
            hidden,
            {"path": "insufficient", "reason": "source_removed", "reference": None, "review_required": True},
        )
        hit["source_refs"].extend([special, b.ref(2)])
        self.assertIsNone(query(resolve)["reference"])
