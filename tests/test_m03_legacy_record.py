"""MAC-DAY-1218 M03 (LL #71): older records of removal intents that used to let a library back in.

An older writer cleared the record by writing a JSON list without a line break. A later append
then glued the new name right after it. ``[]B`` and ``["A"]B`` are such lines. Bytes and names
here are synthetic.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab import membership
from lab.membership import Scope

A, B, C = "alpha", "bravo", "charlie"
NAMED_LIKE_A_LIST = '["x"]'
APPROVED = [A, B, C]


def refusal(path, names):
    raise OSError("synthetic replacement failure")


class M03(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "members.json"
        self.record = Path(tmp.name) / "members.revoked"

    def stored(self, approved, members, record):
        """A saved list and an older record, as they are on disk."""
        self.state.write_text(json.dumps(members))
        self.record.write_text(record, encoding="utf-8")
        self.approved = approved

    def reopen(self):
        return Scope(self.approved, self.state)

    def failing_list(self):
        real = membership._persist_list
        return mock.patch.object(
            membership,
            "_persist_list",
            side_effect=lambda path, names: refusal(path, names) if path == self.state else real(path, names),
        )

    def test_a_name_glued_to_an_empty_older_list_is_still_a_revocation(self):
        self.stored(APPROVED, [B, C], f"[]{B}\n")
        for _ in range(2):  # reopening twice changes nothing
            reopened = self.reopen()
            self.assertEqual(reopened.snapshot(), (C,))
            self.assertFalse(reopened.allows(B))
        self.assertEqual((self.state.read_text(), self.record.read_text()), ('["charlie"]', ""))

    def test_a_name_glued_to_an_older_list_keeps_both_the_history_and_the_new_name(self):
        self.stored(APPROVED, [A, B, C], f'["{A}"]{B}\n')
        reopened = self.reopen()
        self.assertEqual(reopened.snapshot(), (C,))  # A from the older list, B from the glued name
        self.assertEqual(self.reopen().snapshot(), (C,))

    def test_glued_names_survive_a_failed_re_add_and_clear_on_a_normal_one(self):
        self.stored(APPROVED, [B, C], f"[]{B}\n")
        with self.failing_list():
            with self.assertRaises(OSError):
                self.reopen().add(B)
            self.assertFalse(self.reopen().allows(B))
        self.assertIn(B, self.record.read_text())
        self.reopen().add(B)
        self.assertEqual(self.reopen().snapshot(), (B, C))
        self.assertNotIn(B, self.record.read_text())

    def test_a_library_whose_name_looks_like_a_list_is_revoked_under_its_own_name(self):
        # The library is literally named ["x"]. Its plain-text revocation must not be read as
        # "only x is revoked", which would let the library itself back in.
        approved = ["x", NAMED_LIKE_A_LIST, C]
        self.stored(approved, ["x", NAMED_LIKE_A_LIST, C], NAMED_LIKE_A_LIST + "\n")
        reopened = Scope(approved, self.state)
        self.assertFalse(reopened.allows(NAMED_LIKE_A_LIST))
        self.assertTrue(reopened.allows(C))
        # The reading cannot tell the two writings apart, so it refuses both. Refusing x here is
        # the conservative side of that: a false refusal, never a false admission.
        self.assertFalse(reopened.allows("x"))
        self.assertEqual(reopened.snapshot(), (C,))

    def test_ordinary_names_are_read_as_themselves(self):
        for record, out in [(B + "\n", B), ("[west\n", "[west"), (" a b \n", " a b ")]:
            with self.subTest(record=record):
                self.stored([B, "[west", " a b ", C], [B, "[west", " a b ", C], record)
                reopened = self.reopen()
                self.assertEqual(
                    reopened.snapshot(),
                    tuple(name for name in sorted([B, "[west", " a b ", C]) if name != out),
                )
                self.assertNotIn(out, reopened.snapshot())

    def test_a_new_name_is_never_glued_to_an_older_record_without_a_line_break(self):
        self.stored(APPROVED, [A, B, C], f'["{A}"]')  # an older record with no final line break
        with self.failing_list():  # the list cannot be replaced, so the record is what stays
            held = self.reopen()  # recovery cannot rewrite either file
            self.assertEqual(held.snapshot(), (B, C))
            self.assertEqual(self.record.read_text(encoding="utf-8"), f'["{A}"]')  # still no line break
            with self.assertRaises(OSError):
                held.remove(B)
        text = self.record.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n" + B + "\n"))  # on a line of its own
        self.assertNotIn("]" + B, text)
        reopened = self.reopen()
        self.assertEqual(reopened.snapshot(), (C,))  # B is out, and A stayed out

    def test_what_this_writer_produces_never_needs_the_glued_reading(self):
        scope = Scope(APPROVED, self.state)
        for name in APPROVED:
            scope.add(name)
        scope.remove(A)
        with self.failing_list():
            with self.assertRaises(OSError):
                scope.remove(B)
        lines = [line for line in self.record.read_text(encoding="utf-8").split("\n") if line]
        self.assertEqual(lines, [B])  # one plain name per line, each ending with a line break
        self.assertEqual(membership._recorded_names(self.record.read_text(encoding="utf-8")), {B})
