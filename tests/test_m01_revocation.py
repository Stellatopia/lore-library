"""MAC-DAY-1218 M01 (LL #71): a second revocation whose list replacement fails still holds after a restart.

Synthetic temporary files. ``fail_only`` makes the atomic replacement fail for one file only: the
saved list (``state``) or the record of removal intents (``record``), never both at once.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab import membership
from lab.membership import Scope

A, B, C = "alpha", "bravo", "charlie"
APPROVED = [A, B, C]


class M01(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = self.dir / "members.json"
        self.record = self.dir / "members.revoked"
        self.scope = Scope(APPROVED, self.state)
        for name in APPROVED:
            self.scope.add(name)
        self.assertEqual(self.scope.snapshot(), (A, B, C))

    def reopen(self):
        return Scope(APPROVED, self.state)

    def failing(self, target):
        """Fail the replacement of ``target`` only; every other file is written for real."""
        real_list, real_record = membership._persist_list, membership._write_record

        def refuse(path, names):
            if path == target:
                raise OSError("synthetic replacement failure")
            return real_list(path, names)

        def refuse_record(path, names):
            if path == target:
                raise OSError("synthetic replacement failure")
            return real_record(path, names)

        return mock.patch.multiple(membership, _persist_list=refuse, _write_record=refuse_record)

    def record_lines(self):
        if not self.record.exists():
            return []
        return [line for line in self.record.read_text(encoding="utf-8").split("\n") if line]

    def test_second_revocation_with_a_failed_list_replacement_holds_after_a_restart(self):
        self.scope.remove(A)  # a normal first revocation
        self.assertEqual(json.loads(self.state.read_text()), [B, C])
        with self.failing(self.state):
            with self.assertRaises(OSError):
                self.scope.remove(B)
        self.assertEqual(self.scope.snapshot(), (C,))  # refused at once

        with self.failing(self.state):  # storage still down when the scope is reopened
            reopened = self.reopen()
        self.assertEqual(reopened.snapshot(), (C,))  # A and B are both out; C is still usable
        self.assertFalse(reopened.allows(A))
        self.assertFalse(reopened.allows(B))
        self.assertEqual(reopened.pending_revocations, (B,))
        self.assertEqual(json.loads(self.state.read_text()), [B, C])  # the list could not be rewritten
        self.assertEqual(self.record_lines(), [B])  # the intent is there, in the one record format

        recovered = self.reopen()  # storage answers again: the list is rewritten, the record dropped
        self.assertEqual(recovered.snapshot(), (C,))
        self.assertEqual(recovered.pending_revocations, ())
        self.assertEqual(json.loads(self.state.read_text()), [C])
        self.assertEqual(self.record_lines(), [])

    def test_re_add_whose_list_replacement_fails_stays_forbidden_after_a_restart(self):
        with self.failing(self.state):
            with self.assertRaises(OSError):
                self.scope.remove(B)
        with self.failing(self.state):
            with self.assertRaises(OSError):
                self.reopen().add(B)  # the re-add cannot be saved either
            held = self.reopen()  # storage is still down: nothing on disk has changed
        self.assertFalse(held.allows(B))  # the earlier removal is still in force
        self.assertEqual(held.pending_revocations, (B,))
        self.assertEqual(held.snapshot(), (A, C))
        self.assertIn(B, self.record_lines())

    def test_normal_re_add_is_visible_after_a_restart_and_keeps_the_other_members(self):
        with self.failing(self.state):
            with self.assertRaises(OSError):
                self.scope.remove(B)
        restored = self.reopen()
        restored.add(B)
        self.assertEqual(restored.snapshot(), (A, B, C))
        self.assertEqual(self.reopen().snapshot(), (A, B, C))
        self.assertEqual(json.loads(self.state.read_text()), [A, B, C])
        self.assertNotIn(B, self.record_lines())
        self.assertEqual(restored.pending_revocations, ())

    def test_re_add_persists_the_new_state_first_and_the_intent_may_lag_behind(self):
        with self.failing(self.state):
            with self.assertRaises(OSError):
                self.scope.remove(B)
        with self.failing(self.record):  # the list is saved, then the record cannot be cleared
            held = self.reopen()  # recovery rewrites the list but cannot drop the record
            with self.assertRaises(OSError) as raised:
                held.add(B)
        self.assertIn("stays out after a restart", str(raised.exception))
        self.assertFalse(held.allows(B))  # not admitted in this process either
        self.assertEqual(json.loads(self.state.read_text()), [A, B, C])  # the new state is on disk first
        self.assertIn(B, self.record_lines())  # the intent is cleared only afterwards
        self.assertFalse(self.reopen().allows(B))  # so a restart keeps refusing until the re-add is repeated
        self.reopen().add(B)
        self.assertTrue(self.reopen().allows(B))

    def test_intent_record_has_one_format_for_every_write(self):
        self.scope.remove(A)  # intent appended, then the record rewritten without A
        self.assertEqual(self.record_lines(), [])
        for name in (B, C):
            with self.failing(self.state):
                with self.assertRaises(OSError):
                    self.scope.remove(name)
        lines = self.record_lines()
        self.assertEqual(sorted(lines), [B, C])  # one name per line, also after two appends
        self.assertNotIn("[]", self.record.read_text())
        with self.failing(self.state):
            with self.assertRaises(OSError):
                self.reopen().add(B)  # a re-add that cannot be saved leaves the record as it was
        self.assertEqual(sorted(self.record_lines()), [B, C])
        self.reopen()  # recovery rewrites both files
        self.assertEqual((self.record_lines(), json.loads(self.state.read_text())), ([], []))

    def test_valid_older_records_are_still_read(self):
        # One name per line is the one format. An older writer left a JSON list on one line.
        for content, expected in [
            (f"{A}\n{B}\n", (C,)),
            (json.dumps([A, B]) + "\n", (C,)),
            ("[]\n" + B + "\n", (A, C)),  # a list cleared by the older writer, then a line
            ("\n\n" + B + "\n", (A, C)),
        ]:
            with self.subTest(record=content):
                self.state.write_text(json.dumps(APPROVED))
                self.record.write_text(content, encoding="utf-8")
                reopened = self.reopen()
                self.assertEqual((reopened.snapshot(), reopened.pending_revocations), (expected, ()))
                self.assertEqual(json.loads(self.state.read_text()), list(expected))  # recovered
                self.assertEqual(self.record_lines(), [])

    def test_damaged_state_does_not_admit_anyone(self):
        self.scope.remove(A)
        for content in ["", '["bravo",', "not json"]:
            with self.subTest(list=content):
                self.state.write_text(content)
                with self.assertRaises(ValueError):
                    self.reopen()
        self.state.write_text(json.dumps(APPROVED))
        for content in ["null", '{"bravo": true}', "[3]", '"bravo"']:
            with self.subTest(list=content):
                self.state.write_text(content)
                self.assertEqual(self.reopen().snapshot(), ())
        self.state.write_text(json.dumps(APPROVED))
        self.record.write_text('{"bravo": true}\n\nnot a library\n', encoding="utf-8")  # garbage is no name
        self.assertEqual(self.reopen().snapshot(), (A, B, C))

    def test_a_total_write_failure_is_reported_as_not_durable(self):
        with (
            mock.patch.object(membership, "_append_line", side_effect=OSError("synthetic")),
            self.failing(self.state),
        ):
            with self.assertRaises(OSError) as raised:
                self.scope.remove(B)
        self.assertFalse(self.scope.allows(B))
        self.assertIn("only in this process", str(raised.exception))
