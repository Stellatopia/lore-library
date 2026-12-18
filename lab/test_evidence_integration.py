"""LL #60: evidence independence, withdrawal and failure separation on the PR #56 candidate paths.

Runs the candidate's own code (``membership.Source`` and ``Scope``, ``evidence.choose_ref``,
``page.answer``, ``query.query``) over the original synthetic files in ``fixtures/evidence``.
``Library`` is a test double for the served resolve and access decisions: it returns what the
candidate's resolver contract returns (see ``evidence.locate``) and refuses a library the scope no
longer admits. It is not the product's database or service; those are checked by the PostgreSQL
suites. Behaviour the candidate does not have is recorded as failing tests in
``test_evidence_gaps.py``.

Libraries are named with UUID-shaped identifiers, as the served API names them: the candidate's
reference validator only accepts such identifiers on the page path.

Fixture lines: harbor facts are on line 2; the annual report's spare-parts fact is on line 4; the
correction notice and the regulator note state theirs on line 3.
"""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

import query as companion
from evidence import choose_ref
from membership import Scope, Source
from page import answer

FIXTURES = Path(__file__).with_name("fixtures") / "evidence"
WEST = "00000000-0000-0000-0000-00000000aa01"
EAST = "00000000-0000-0000-0000-00000000bb02"
REPORTS = "00000000-0000-0000-0000-00000000cc03"
SPARE = "spare parts supply"
REPORT, CORRECTION, REGULATOR = 4, 3, 3  # the line of each document's spare-parts statement


def text(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def line(source, number):
    return source.text.splitlines()[number - 1]


def mentioning(fragment):
    needle = fragment.lower()
    return lambda candidate: isinstance(candidate, str) and needle in candidate.lower()


class Library:
    """Test double: imported originals keyed by the candidate's own source identity."""

    def __init__(self):
        self.originals = {}

    def upload(self, library, filename, content):
        source = Source(library, filename, 1, content)
        key = source.ref(1)["source_id"]
        if key in self.originals:
            raise AssertionError(f"{library}/{filename}: a second upload replaced the first one")
        self.originals[key] = source
        return source

    def resolver(self, scope, inspected):
        """The resolver contract of ``evidence.locate`` plus the live permission of the scope."""

        def resolve(ref):
            source = self.originals.get(ref["source_id"])
            inspected.append(ref["source_id"])
            first_line = source.ref(1) if source else None
            if not source or not scope.allows(source.library):
                return None
            if first_line["content_sha256"] != ref["content_sha256"] or source.version != ref["version"]:
                return dict(ref, status="failed", error="stale reference")
            if not 1 <= ref["start_line"] <= len(source.text.splitlines()):
                return None
            if ref["end_line"] != ref["start_line"]:
                return None
            return dict(
                source.ref(ref["start_line"]),
                status="resolved",
                content_hash_verified=True,
                text=line(source, ref["start_line"]),
            )

        return resolve


def first(library_id, references, resolve, supports):
    return choose_ref(library_id, {"source_refs": list(references)}, [], resolve, supports)


class Independence(unittest.TestCase):
    def setUp(self):
        self.service = Library()
        self.scope = Scope([WEST, EAST, REPORTS])
        for name in [WEST, EAST, REPORTS]:
            self.scope.add(name)
        self.inspected = []
        self.resolve = self.service.resolver(self.scope, self.inspected)

    def test_same_filename_in_two_libraries_is_two_independent_sources(self):
        west = self.service.upload(WEST, "harbor.md", text("harbor-west.md"))
        east = self.service.upload(EAST, "harbor.md", text("harbor-east.md"))
        self.assertNotEqual(west.ref(2)["source_id"], east.ref(2)["source_id"])
        self.assertEqual(line(west, 2), "The west ferry leaves at 09:15.")
        self.assertEqual(line(east, 2), "The east ferry leaves at 11:40.")
        self.assertEqual(self.resolve(west.ref(2))["text"], line(west, 2))
        self.assertEqual(self.resolve(east.ref(2))["text"], line(east, 2))
        self.inspected.clear()
        self.assertEqual(
            first(WEST, [east.ref(2), west.ref(2)], self.resolve, mentioning("09:15")), west.ref(2)
        )
        self.assertEqual(self.inspected, [west.ref(2)["source_id"]])  # east's reference never reached resolve
        self.assertIsNone(first(EAST, [west.ref(2)], self.resolve, mentioning("09:15")))

    def test_three_independent_sources_in_one_library_each_verify_alone(self):
        report = self.service.upload(REPORTS, "annual-report.md", text("annual-report.md"))
        correction = self.service.upload(REPORTS, "correction-notice.md", text("correction-notice.md"))
        regulator = self.service.upload(REPORTS, "regulator-note.md", text("regulator-note.md"))
        self.assertEqual(len({s.ref(1)["source_id"] for s in (report, correction, regulator)}), 3)
        statements = [
            (report, REPORT, "Spare parts supply: 8 years."),
            (
                correction,
                CORRECTION,
                "Corrects the Year 3 annual report: spare parts supply is 10 years, not 8 years.",
            ),
            (regulator, REGULATOR, "Minimum spare parts supply for hedge shears: 7 years."),
        ]
        for source, number, expected in statements:
            with self.subTest(source=source.filename):
                result = self.resolve(source.ref(number))
                self.assertEqual(
                    (result["status"], result["text"], result["start_line"], result["source_id"]),
                    ("resolved", expected, number, source.ref(number)["source_id"]),
                )
        # Rank order alone selects. No document invalidates another and no date is consulted:
        # the same three references resolve whichever one is listed first.
        for order in [[0, 1, 2], [2, 1, 0], [1, 2, 0]]:
            with self.subTest(order=order):
                self.inspected.clear()
                found = first(
                    REPORTS,
                    [statements[i][0].ref(statements[i][1]) for i in order],
                    self.resolve,
                    mentioning(SPARE),
                )
                chosen = statements[order[0]]  # the first reference listed is the one selected
                self.assertEqual(found, chosen[0].ref(chosen[1]))
                self.assertEqual(len(self.inspected), 1)
        self.assertEqual(
            self.resolve(report.ref(REPORT))["text"], statements[0][2]
        )  # still valid after the others

    def test_technical_revision_and_hash_are_identity_not_validity(self):
        report = self.service.upload(REPORTS, "annual-report.md", text("annual-report.md"))
        good = report.ref(REPORT)
        for label, change in [
            ("version bumped", {"version": 2}),
            ("hash changed", {"content_sha256": "0" * 64}),
            ("line out of range", {"start_line": 99, "end_line": 99}),
            ("other library", {"library_id": EAST}),
        ]:
            with self.subTest(change=label):
                self.assertIsNone(first(REPORTS, [dict(good, **change)], self.resolve, mentioning(SPARE)))
        # The same text as a new edition verifies only under its own version and identity.
        edition = Source(REPORTS, "annual-report.md", 2, report.text)
        self.service.originals[edition.ref(1)["source_id"]] = edition
        self.assertIsNone(first(REPORTS, [good], self.resolve, mentioning(SPARE)))
        self.assertEqual(
            first(REPORTS, [edition.ref(REPORT)], self.resolve, mentioning(SPARE)), edition.ref(REPORT)
        )


class Withdrawal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "members.json"
        self.approved = [WEST, EAST]
        self.scope = Scope(self.approved, self.state)
        for name in self.approved:
            self.scope.add(name)
        self.service = Library()
        self.west = self.service.upload(WEST, "harbor.md", text("harbor-west.md"))
        self.east = self.service.upload(EAST, "harbor.md", text("harbor-east.md"))
        self.meta = {
            s.ref(1)["source_id"]: {"version": 1, "sha256": s.ref(1)["content_sha256"]}
            for s in (self.west, self.east)
        }

    def resolve(self, scope=None):
        return self.service.resolver(scope or self.scope, [])

    def test_removing_the_only_admitted_library_leaves_no_path_and_no_old_answer(self):
        east_ref = self.east.ref(2)
        self.assertEqual(first(EAST, [east_ref], self.resolve(), mentioning("11:40")), east_ref)
        self.scope.remove(EAST)
        self.assertIsNone(first(EAST, [east_ref], self.resolve(), mentioning("11:40")))
        # The unaffected library stays readable; east is not reachable from west either.
        self.assertEqual(
            first(WEST, [self.west.ref(2)], self.resolve(), mentioning("09:15")), self.west.ref(2)
        )
        self.assertIsNone(first(WEST, [east_ref], self.resolve(), mentioning("11:40")))
        # Access changed, not the file: the retained original still verifies once readmitted.
        self.assertEqual(self.east.text, text("harbor-east.md"))
        self.scope.add(EAST)
        self.assertEqual(first(EAST, [east_ref], self.resolve(), mentioning("11:40")), east_ref)

    def test_reopen_keeps_the_removal_and_the_allowlist_bounds_the_saved_list(self):
        self.scope.remove(EAST)
        reopened = Scope(self.approved, self.state)
        self.assertEqual(reopened.snapshot(), (WEST,))
        self.assertIsNone(first(EAST, [self.east.ref(2)], self.resolve(reopened), mentioning("11:40")))
        self.assertEqual(
            first(WEST, [self.west.ref(2)], self.resolve(reopened), mentioning("09:15")), self.west.ref(2)
        )
        self.assertEqual(json.loads(self.state.read_text()), [WEST])  # the saved list after the removal
        self.assertFalse(Scope([WEST], self.state).allows(EAST))
        self.assertEqual(Scope([EAST, WEST], self.state).snapshot(), (WEST,))

    def test_page_citations_follow_live_permission_for_each_library(self):
        self.scope.remove(EAST)
        page = (
            f"[[src:{self.west.ref(2)['source_id']}#L2]]\n"
            f"Summary written earlier: [[src:{self.east.ref(2)['source_id']}#L2]]\n"
        )
        calls = []

        def read(library, filename):
            calls.append((library, filename))
            return page

        hit = {"document": {"filename": "01-harbor.md"}}
        found = answer(EAST, hit, read, dict(self.meta), self.resolve(), mentioning("11:40"))
        self.assertEqual(found, {"path": "insufficient", "reference": None})
        found = answer(WEST, hit, read, dict(self.meta), self.resolve(), mentioning("09:15"))
        # A page citation carries no filename; it is otherwise the same reference.
        expected = {key: value for key, value in self.west.ref(2).items() if key != "filename"}
        self.assertEqual((found["path"], found["reference"]), ("page", expected))
        self.assertEqual(calls, [(EAST, "01-harbor.md"), (WEST, "01-harbor.md")])
        self.assertNotIn("11:40", str(found))

    def test_a_summary_line_is_never_evidence_only_the_original_line_is(self):
        report = self.service.upload(WEST, "annual-report.md", text("annual-report.md"))
        correction = self.service.upload(WEST, "correction-notice.md", text("correction-notice.md"))
        for source in (report, correction):
            self.meta[source.ref(1)["source_id"]] = {
                "version": 1,
                "sha256": source.ref(1)["content_sha256"],
            }
        hit = {"document": {"filename": "01-analysis.md"}}

        def analysis(cited):
            return f"# Analysis\nSpare parts supply is 10 years. [[src:{cited[0]}#L{cited[1]}]]\n"

        def ask(cited):
            return answer(
                WEST,
                hit,
                lambda *_: analysis(cited),
                dict(self.meta),
                self.resolve(),
                mentioning("10 years"),
            )

        report_citation = (report.ref(1)["source_id"], REPORT)
        correction_citation = (correction.ref(1)["source_id"], CORRECTION)
        # Citing the report cannot support "10 years": its line 4 says 8 years, and the summary
        # sentence in the page itself is never offered as evidence.
        self.assertEqual(ask(report_citation), {"path": "insufficient", "reference": None})
        found = ask(correction_citation)
        self.assertEqual(
            (found["path"], found["reference"]["source_id"], found["reference"]["start_line"]),
            ("page", correction_citation[0], CORRECTION),
        )
        # Removing the correction leaves the summary without any support.
        self.service.originals.pop(correction_citation[0])
        self.assertEqual(ask(correction_citation), {"path": "insufficient", "reference": None})


class RestartRecovery(unittest.TestCase):
    """#60 steps 3 and 4: what a restart reads after an interrupted save or a damaged list."""

    def state(self, tmp, content=None):
        state = Path(tmp) / "members.json"
        if content is not None:
            state.write_text(content)
        return state

    def test_a_leftover_partial_file_is_never_read_as_the_saved_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.state(tmp, json.dumps([WEST]))
            (Path(tmp) / "members.partial").write_text(json.dumps([WEST, EAST]))  # an interrupted save
            reopened = Scope([WEST, EAST], state)
            self.assertEqual(reopened.snapshot(), (WEST,))  # only the replaced list counts
            self.assertIsNone(Library().resolver(reopened, [])(Source(EAST, "harbor.md", 1, "x").ref(1)))

    def test_a_damaged_saved_list_refuses_to_start_instead_of_admitting_anyone(self):
        with tempfile.TemporaryDirectory() as tmp:
            for content in ["", "[WEST,", "not json"]:  # unreadable as a file
                with self.subTest(content=content):
                    state = self.state(tmp, content)
                    with self.assertRaises((ValueError, AttributeError, TypeError)):
                        Scope([WEST, EAST], state)

    def test_saved_content_that_is_not_a_list_of_names_admits_no_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            for content in ["null", "{}", json.dumps({WEST: True}), '["west", 3]']:
                with self.subTest(content=content):
                    reopened = Scope([WEST, EAST], self.state(tmp, content))
                    self.assertEqual(reopened.snapshot(), ())  # no key or value of it is a member

    def test_an_empty_saved_list_admits_no_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            reopened = Scope([WEST, EAST], self.state(tmp, "[]"))
            self.assertEqual(reopened.snapshot(), ())
            self.assertFalse(reopened.allows(WEST))


class FailureSeparation(unittest.TestCase):
    """An unavailable service raises; missing evidence is a result that carries no text."""

    LIBRARY = "00000000-0000-0000-0000-00000000aa01"

    def test_unavailable_resolver_raises_instead_of_returning_insufficient(self):
        source = Source("west", "harbor.md", 1, text("harbor-west.md"))

        def unavailable(_):
            raise OSError("synthetic storage outage")

        with self.assertRaises(OSError):
            first("west", [source.ref(2)], unavailable, mentioning("ferry"))

    def test_query_separates_missing_evidence_from_an_outage(self):
        west = Source(self.LIBRARY, "harbor.md", 1, "The west ferry leaves at 09:15.")
        hit = {"document": {"filename": "01-harbor.md"}, "source_refs": [west.ref(1)]}
        root = f"/v1/libraries/{self.LIBRARY}"

        def served(path, data=None, text=False):
            if path.endswith("/search"):
                return {"hits": [hit]}
            if path.endswith("/resolve"):
                return dict(data["source_ref"], status="failed", error="synthetic refusal")
            if path.endswith("/sources?limit=100&offset=0"):
                item = {"id": west.ref(1)["source_id"], "version": 1, "sha256": west.ref(1)["content_sha256"]}
                return {"items": [item], "next_offset": None}
            if path.endswith("/wiki/01-harbor.md"):
                return "# Harbor\nNo citation in this page.\n"
            raise AssertionError(path)

        asks = mentioning("09:15")
        self.assertEqual(
            companion.query(served, self.LIBRARY, "ferry", asks), {"path": "insufficient", "reference": None}
        )

        def failing(failure):
            def request(*_args, **_keywords):
                raise failure

            return request

        outage = HTTPError(
            root + "/search", 503, "Synthetic unavailable", {}, io.BytesIO(b"synthetic-private-detail")
        )
        with self.assertRaises(HTTPError):
            companion.query(failing(outage), self.LIBRARY, "ferry", asks)
        with self.assertRaises(URLError):
            companion.query(failing(URLError("synthetic refusal")), self.LIBRARY, "ferry", asks)
        with mock.patch("builtins.print") as printed:
            companion.query(served, self.LIBRARY, "ferry", asks)
        printed.assert_not_called()
