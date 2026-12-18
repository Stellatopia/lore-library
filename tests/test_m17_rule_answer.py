"""MAC-DAY-1218 M17 (LL #60): a general rule and its exception, decided for one person on one day.

The two synthetic originals are ``rule-a.md`` and ``exception-b.md`` of ``lab/fixtures/evidence``,
line 3 of each. The resolver answers from real ``Source`` objects the way a served resolve does.
"""

import unittest
from pathlib import Path

from membership import Source
from rule_answer import decide

LIBRARY = "00000000-0000-0000-0000-00000000aa17"
OTHER_LIBRARY = "00000000-0000-0000-0000-00000000bb17"
IDENTITY = ("library_id", "source_id", "version", "content_sha256", "start_line", "end_line")
DATES = ("published", "ingested", "valid_from", "valid_until")
LINE = 3  # where each fixture states its rule; line 2 states the day it is effective from
FIXTURES = Path(__file__).resolve().parents[1] / "lab" / "fixtures" / "evidence"
GENERAL = Source(
    LIBRARY,
    "rule-a.md",
    1,
    (FIXTURES / "rule-a.md").read_text(encoding="utf-8"),
    valid_from="4023-01-01",
)
EXCEPTION = Source(
    LIBRARY,
    "exception-b.md",
    1,
    (FIXTURES / "exception-b.md").read_text(encoding="utf-8"),
    valid_from="4023-06-01",
    valid_until="4024-06-01",
)
NOTHING = {"status": "insufficient", "reference": None}
ASK = {"status": "clarify", "reference": None}


def booking(text):
    return isinstance(text, str) and "book" in text.lower()


def answer_for(source, ref):
    """What a served resolve answers for one line of an original."""
    line = ref["start_line"]
    return dict(
        source.ref(line),
        **source.dates(),
        status="resolved",
        content_hash_verified=True,
        text=source.text.splitlines()[line - 1],
    )


class Originals:
    """Answers each reference from its original and counts the resolutions."""

    def __init__(self):
        self.sources = {GENERAL.source_id: GENERAL, EXCEPTION.source_id: EXCEPTION}
        self.denied = set()
        self.alter = {}  # source_id -> function(answer) that damages its answer
        self.count = {}

    def resolver(self):
        def resolve(ref):
            self.count[ref["source_id"]] = self.count.get(ref["source_id"], 0) + 1
            source = self.sources.get(ref["source_id"])
            if source is None or ref["source_id"] in self.denied:
                return None
            answer = answer_for(source, ref)
            return self.alter[ref["source_id"]](answer) if ref["source_id"] in self.alter else answer

        return resolve


class Decision(unittest.TestCase):
    def setUp(self):
        self.originals = Originals()
        self.rule = GENERAL.ref(LINE)
        self.special = EXCEPTION.ref(LINE)

    def decide(self, as_of, condition, general=None, exception=None, supports=booking, resolve=None):
        return decide(
            LIBRARY,
            general if general is not None else self.rule,
            exception if exception is not None else self.special,
            resolve or self.originals.resolver(),
            supports,
            as_of=as_of,
            condition=condition,
        )

    def chosen(self, found, status, source):
        self.assertEqual(found["status"], status)
        self.assertEqual(set(found), {"status", "reference"})
        self.assertEqual(set(found["reference"]), set(IDENTITY) | set(DATES))
        identity = {field: found["reference"][field] for field in IDENTITY}
        self.assertEqual(identity, {field: source.ref(LINE)[field] for field in IDENTITY})
        self.assertEqual({field: found["reference"][field] for field in DATES}, source.dates())

    def test_an_ordinary_member_gets_the_general_rule(self):
        for as_of in ("4023-01-01", "4023-03-01", "4023-06-01", "4023-08-01"):
            with self.subTest(as_of=as_of):
                self.chosen(self.decide(as_of, False), "general", GENERAL)

    def test_a_season_pass_holder_gets_the_exception(self):
        for as_of in ("4023-06-01", "4023-08-01", "4024-05-31"):
            with self.subTest(as_of=as_of):
                self.chosen(self.decide(as_of, True), "exception", EXCEPTION)

    def test_an_unknown_case_inside_the_exception_s_days_asks_and_returns_no_reference(self):
        for as_of in ("4023-06-01", "4023-08-01", "4024-05-31"):
            with self.subTest(as_of=as_of):
                self.assertEqual(self.decide(as_of, None), ASK)
        self.assertEqual(self.originals.count, {GENERAL.source_id: 3, EXCEPTION.source_id: 3})

    def test_an_unknown_case_outside_the_exception_s_days_gets_the_general_rule(self):
        self.chosen(self.decide("4023-03-01", None), "general", GENERAL)  # not in force yet
        self.chosen(self.decide("4023-05-31", None), "general", GENERAL)
        self.chosen(self.decide("4024-06-01", None), "general", GENERAL)  # expired the day before

    def test_before_the_general_rule_is_in_force_nothing_is_answered(self):
        self.assertEqual(self.decide("4022-12-31", False), NOTHING)
        self.assertEqual(self.decide("4022-12-31", None), NOTHING)

    def test_a_withdrawn_exception_is_insufficient_and_never_the_general_rule(self):
        self.originals.denied.add(EXCEPTION.source_id)
        for as_of, condition in [
            ("4023-08-01", False),
            ("4023-08-01", True),
            ("4023-08-01", None),
            ("4023-03-01", False),
            ("4024-07-01", False),
        ]:
            with self.subTest(as_of=as_of, condition=condition):
                self.assertEqual(self.decide(as_of, condition), NOTHING)

    def test_a_withdrawn_general_rule_is_insufficient(self):
        self.originals.denied.add(GENERAL.source_id)
        for condition in (False, True, None):
            with self.subTest(condition=condition):
                self.assertEqual(self.decide("4023-08-01", condition), NOTHING)

    def test_an_exception_whose_answer_cannot_be_trusted_is_insufficient(self):
        damage = {
            "hash not verified": lambda answer: dict(answer, content_hash_verified=False),
            "failed status": lambda answer: dict(answer, status="failed"),
            "no text": lambda answer: {k: v for k, v in answer.items() if k != "text"},
            "another hash": lambda answer: dict(answer, content_sha256="0" * 64),
            "another line": lambda answer: dict(answer, start_line=LINE + 1, end_line=LINE + 1),
            "text that does not say it": lambda answer: dict(answer, text="Unrelated sentence."),
            "not an object": lambda answer: "resolved",
            "nothing": lambda answer: None,
        }
        for label, alter in damage.items():
            with self.subTest(damage=label):
                self.originals = Originals()
                self.originals.alter[EXCEPTION.source_id] = alter
                self.assertEqual(self.decide("4023-08-01", False), NOTHING)
                self.assertEqual(
                    self.decide("4023-03-01", False), NOTHING
                )  # even on a day it would not apply
                self.assertEqual(
                    self.decide("4023-08-01", None), NOTHING
                )  # and it cannot be asked about either

    def test_a_general_rule_whose_answer_cannot_be_trusted_is_insufficient(self):
        for alter in (
            lambda answer: dict(answer, text="Unrelated sentence."),
            lambda answer: dict(answer, content_hash_verified=False),
            lambda answer: dict(answer, status="denied"),
        ):
            with self.subTest(alter=alter):
                self.originals = Originals()
                self.originals.alter[GENERAL.source_id] = alter
                self.assertEqual(self.decide("4023-08-01", False), NOTHING)
                self.assertEqual(self.decide("4023-08-01", True), NOTHING)

    def test_a_subject_neither_line_supports_is_insufficient(self):
        self.assertEqual(self.decide("4023-08-01", False, supports=lambda text: False), NOTHING)

    def test_permission_that_changes_between_decisions_is_read_again(self):
        inner = self.originals.resolver()
        state = {"denied": False}

        def resolve(ref):
            return None if ref["source_id"] == EXCEPTION.source_id and state["denied"] else inner(ref)

        first = decide(
            LIBRARY, self.rule, self.special, resolve, booking, as_of="4023-08-01", condition=False
        )
        self.assertEqual(first["status"], "general")
        state["denied"] = True
        second = decide(
            LIBRARY, self.rule, self.special, resolve, booking, as_of="4023-08-01", condition=False
        )
        self.assertEqual(second, NOTHING)  # nothing of the first decision is reused
        state["denied"] = False
        third = decide(
            LIBRARY, self.rule, self.special, resolve, booking, as_of="4023-08-01", condition=False
        )
        self.assertEqual(third, first)
        self.assertEqual(
            self.originals.count, {GENERAL.source_id: 3, EXCEPTION.source_id: 2}
        )  # not reached in the second

    def test_each_original_is_resolved_at_most_once_per_decision(self):
        self.decide("4023-08-01", None)
        self.assertEqual(self.originals.count, {GENERAL.source_id: 1, EXCEPTION.source_id: 1})
        self.originals.denied.add(GENERAL.source_id)
        self.decide("4023-08-01", True)
        self.assertEqual(
            self.originals.count[GENERAL.source_id], 2
        )  # refused, so the exception was not asked for
        self.assertEqual(self.originals.count[EXCEPTION.source_id], 1)

    def test_one_original_cannot_be_both_the_rule_and_its_exception(self):
        self.assertEqual(self.decide("4023-08-01", False, exception=self.rule), NOTHING)
        self.assertEqual(
            self.decide("4023-08-01", False, exception=GENERAL.ref(2)), NOTHING
        )  # another line, same original
        self.assertEqual(self.decide("4023-03-01", False, general=self.special), NOTHING)
        self.assertEqual(self.originals.count, {})  # refused before anything is resolved

    def test_an_original_of_another_library_is_never_resolved(self):
        foreign = dict(self.special, library_id=OTHER_LIBRARY)
        self.assertEqual(self.decide("4023-08-01", False, exception=foreign), NOTHING)
        self.assertNotIn(EXCEPTION.source_id, self.originals.count)
        self.assertEqual(self.decide("4023-08-01", False, general=foreign), NOTHING)
        self.assertEqual(
            self.decide("4023-08-01", False, general={**self.rule, "library_id": OTHER_LIBRARY}), NOTHING
        )

    def test_something_that_is_not_a_reference_is_insufficient(self):
        for bad in (None, "reference", {}, {"source_id": GENERAL.source_id}, [self.special]):
            with self.subTest(bad=bad):
                for general, exception in ((self.rule, bad), (bad, self.special)):
                    self.assertEqual(
                        decide(
                            LIBRARY,
                            general,
                            exception,
                            self.originals.resolver(),
                            booking,
                            as_of="4023-08-01",
                            condition=False,
                        ),
                        NOTHING,
                    )
        # What is not a reference is never resolved. The good rule was read once per decision.
        self.assertNotIn(EXCEPTION.source_id, self.originals.count)
        self.assertLessEqual(self.originals.count.get(GENERAL.source_id, 0), 5)

    def test_dates_that_are_missing_damaged_or_inverted_on_either_side_are_insufficient(self):
        def drop(name):
            return lambda answer: {k: v for k, v in answer.items() if k != name}

        damage = {
            "no valid_until": drop("valid_until"),
            "no valid_from": drop("valid_from"),
            "damaged date": lambda answer: dict(answer, valid_from="4023-13-01"),
            "a date that is not a string": lambda answer: dict(answer, valid_until=40240601),
            "inverted": lambda answer: dict(answer, valid_from="4024-06-01", valid_until="4023-06-01"),
            "equal": lambda answer: dict(answer, valid_from="4023-06-01", valid_until="4023-06-01"),
            "damaged publication date": lambda answer: dict(answer, published="not a day"),
        }
        for side, source in (("exception", EXCEPTION), ("general", GENERAL)):
            for label, alter in damage.items():
                with self.subTest(side=side, damage=label):
                    self.originals = Originals()
                    self.originals.alter[source.source_id] = alter
                    self.assertEqual(self.decide("4023-08-01", False), NOTHING)
                    self.assertEqual(self.decide("4023-03-01", False), NOTHING)
                    self.assertEqual(self.decide("4023-08-01", None), NOTHING)

    def test_an_original_with_unknown_bounds_constrains_nothing(self):
        unbounded = Source(LIBRARY, "exception-b.md", 1, EXCEPTION.text)
        self.originals.sources[EXCEPTION.source_id] = unbounded
        self.chosen(self.decide("4023-08-01", True), "exception", unbounded)
        self.assertEqual(
            self.decide("4023-08-01", None), ASK
        )  # in force on that day, so the case must be known
        self.assertEqual(self.decide("0001-01-01", None), NOTHING)  # the general rule is not in force then

    def test_the_day_and_the_case_are_checked_before_anything_is_resolved(self):
        for condition in (0, 1, "yes", "true", "", [], {}, 1.0):
            with self.subTest(condition=condition):
                with self.assertRaises(ValueError):
                    self.decide("4023-08-01", condition)
        for as_of in ("4023-13-01", "4023-02-29", "yesterday", "", None, 40230801, True):
            with self.subTest(as_of=as_of):
                with self.assertRaises(ValueError):
                    self.decide(as_of, False)
        self.assertEqual(self.originals.count, {})

    def test_a_resolver_that_fails_is_passed_on(self):
        def down(_ref):
            raise OSError("synthetic outage")

        with self.assertRaises(OSError):
            decide(LIBRARY, self.rule, self.special, down, booking, as_of="4023-08-01", condition=False)
        inner = self.originals.resolver()

        def down_on_exception(ref):
            if ref["source_id"] == EXCEPTION.source_id:
                raise OSError("synthetic outage")
            return inner(ref)

        with self.assertRaises(OSError):  # a failure is not an exception that does not apply
            decide(
                LIBRARY,
                self.rule,
                self.special,
                down_on_exception,
                booking,
                as_of="4023-08-01",
                condition=False,
            )
        self.assertEqual(self.originals.count, {GENERAL.source_id: 1})

    def test_the_roles_come_from_the_caller_not_from_an_order(self):
        swapped = decide(
            LIBRARY,
            self.special,
            self.rule,
            self.originals.resolver(),
            booking,
            as_of="4023-08-01",
            condition=False,
        )
        self.assertEqual(swapped["status"], "general")
        self.assertEqual(swapped["reference"]["source_id"], EXCEPTION.source_id)  # it is the general rule now


class ImportedModules(unittest.TestCase):
    def test_the_two_modules_taken_from_pr_91_answer_as_there(self):
        import effective_dates
        import select_rule

        self.assertTrue(effective_dates.in_window((None, None), effective_dates.parse_date("4023-08-01")))
        self.assertEqual(
            select_rule.solve(
                {
                    "at": "4023-08-01",
                    "general": None,
                    "exception": {"from": "4023-06-01"},
                    "withdrawn": False,
                    "condition": None,
                }
            ),
            "clarify",
        )
        self.assertEqual(
            select_rule.solve(
                {
                    "at": "4023-08-01",
                    "general": None,
                    "exception": {"from": "4023-06-01"},
                    "withdrawn": True,
                    "condition": True,
                }
            ),
            "A",
        )
