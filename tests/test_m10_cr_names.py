"""MAC-DAY-1218 M10 (LL #71): a library whose name holds a carriage return stays revoked.

The list is JSON and keeps a CR as the two characters ``\\r``. The record of removal intents is
plain text, and it used to be read with newline translation, which turned the CR into a line break:
``A<CR>2`` came back as the two names ``A`` and ``2``. Synthetic temporary files.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab import membership
from lab.membership import Scope

CR = "\r"
INSIDE = "A" + CR + "2"  # a CR in the middle of a name
TRAILING = "A" + CR  # a CR at the end of a name
B = "bravo"


def list_only_failing(state):
    """The saved list cannot be replaced; the record of intents can be written."""
    real = membership._persist_list
    return mock.patch.object(
        membership, "_persist_list", side_effect=lambda path, names: _refuse(path, state, names, real)
    )


def _refuse(path, state, names, real):
    if path == state:
        raise OSError("synthetic replacement failure")
    return real(path, names)


class CarriageReturn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "members.json"
        self.record = Path(tmp.name) / "members.revoked"

    def scenario(self, approved):
        scope = Scope(approved, self.state)
        for name in approved:
            scope.add(name)
        return scope

    def record_bytes(self):
        return self.record.read_bytes() if self.record.exists() else b""

    def test_a_name_with_a_cr_inside_stays_revoked_after_a_restart(self):
        approved = [INSIDE, "A", "2", B]
        scope = self.scenario(approved)
        with list_only_failing(self.state):
            with self.assertRaises(OSError):
                scope.remove(INSIDE)
        self.assertFalse(scope.allows(INSIDE))
        self.assertIn(INSIDE.encode("utf-8"), self.record_bytes())  # the CR is one character of the name
        self.assertNotIn(b"A\n2", self.record_bytes())  # written as the name is, not as two lines
        reopened = Scope(approved, self.state)
        self.assertFalse(reopened.allows(INSIDE))
        self.assertEqual(reopened.snapshot(), ("2", "A", B))  # the short names are not hit by it
        self.assertEqual(json.loads(self.state.read_text()), sorted(["A", "2", B]))

    def test_a_name_with_a_trailing_cr_stays_revoked_and_the_short_name_stays(self):
        approved = [TRAILING, "A", B]
        scope = self.scenario(approved)
        with list_only_failing(self.state):
            with self.assertRaises(OSError):
                scope.remove(TRAILING)
        reopened = Scope(approved, self.state)
        self.assertEqual(reopened.snapshot(), ("A", B))

    def test_a_revoked_short_name_does_not_hit_the_name_that_contains_it(self):
        approved = [INSIDE, "A", "2", B]
        scope = self.scenario(approved)
        with list_only_failing(self.state):
            with self.assertRaises(OSError):
                scope.remove("A")
        reopened = Scope(approved, self.state)
        self.assertFalse(reopened.allows("A"))
        self.assertTrue(reopened.allows(INSIDE))  # a different library
        self.assertTrue(reopened.allows("2"))
        self.assertEqual(reopened.snapshot(), tuple(sorted([INSIDE, "2", B])))

    def test_adjacent_short_names_are_read_as_themselves(self):
        approved = ["A", "2", B]
        scope = self.scenario(approved)
        with list_only_failing(self.state):
            with self.assertRaises(OSError):
                scope.remove("2")
        reopened = Scope(approved, self.state)
        self.assertEqual(reopened.snapshot(), ("A", B))

    def test_a_normal_revocation_of_such_a_name_needs_no_recovery(self):
        approved = [INSIDE, TRAILING, B]
        scope = self.scenario(approved)
        scope.remove(INSIDE)
        scope.remove(TRAILING)
        self.assertEqual(Scope(approved, self.state).snapshot(), (B,))
        self.assertEqual(self.record_bytes(), b"")  # rewritten in the one format, nothing left

    def test_reading_the_record_does_not_translate_line_breaks(self):
        names = membership._recorded_names(INSIDE + "\n" + TRAILING + "\n" + B + "\n")
        self.assertEqual(names, {INSIDE, TRAILING, B})
        self.assertNotIn("A", names)
        self.assertNotIn("2", names)

    def test_a_record_that_is_not_utf8_refuses_to_open(self):
        self.state.write_text(json.dumps([B]))
        self.record.write_bytes(b"\xff\xfe\n")
        with self.assertRaises(ValueError):
            Scope([B], self.state)

    def test_older_records_keep_their_conservative_reading(self):
        approved = [B, "charlie"]
        self.state.write_text(json.dumps(approved))
        self.record.write_text("[]" + B + "\n", encoding="utf-8")
        self.assertEqual(Scope(approved, self.state).snapshot(), ("charlie",))
