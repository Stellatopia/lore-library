"""MAC-DAY-1218 M07 (LL #71): a removal that could not be persisted at all can be retried.

Synthetic temporary files. ``both_failing`` makes the record of intents and the saved list fail at
once: the removal holds in the process only. ``list_failing`` fails the saved list only: the
intent is on disk, so the removal holds after a restart.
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
DOWN = OSError("synthetic storage failure")


def no_write(path, names):
    raise DOWN


def no_append(path, name):
    raise DOWN


def both_failing():
    return mock.patch.multiple(
        membership, _persist_list=no_write, _write_record=no_write, _append_line=no_append
    )


def list_failing():
    return mock.patch.object(membership, "_persist_list", no_write)


class M07(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "members.json"
        self.scope = Scope(APPROVED, self.state)
        for name in APPROVED:
            self.scope.add(name)
        self.assertEqual(self.scope.snapshot(), (A, B, C))
        self.assertEqual(json.loads(self.state.read_text()), APPROVED)

    def reopen(self):
        return Scope(APPROVED, self.state)

    def test_a_removal_that_could_not_be_persisted_is_retried_by_asking_again(self):
        with both_failing():
            with self.assertRaises(OSError) as first:
                self.scope.remove(A)
        self.assertIn("only in this process", str(first.exception))
        self.assertFalse(self.scope.allows(A))  # refused in this process
        self.assertTrue(self.scope.allows(B))
        self.scope.remove(A)  # storage is back: asking again persists it
        self.assertEqual(json.loads(self.state.read_text()), [B, C])
        reopened = self.reopen()
        self.assertEqual(reopened.snapshot(), (B, C))  # A stays out after a restart

    def test_two_double_failures_in_a_row_keep_reporting_and_do_not_touch_b(self):
        for _attempt in (1, 2):
            with both_failing():
                with self.assertRaises(OSError) as again:
                    self.scope.remove(A)
            self.assertIn("only in this process", str(again.exception))
            self.assertFalse(self.scope.allows(A))
            self.assertTrue(self.scope.allows(B))
            self.assertEqual(json.loads(self.state.read_text()), APPROVED)  # nothing reached disk
        self.scope.remove(A)
        self.assertEqual(self.reopen().snapshot(), (B, C))

    def test_without_a_retry_the_removal_does_not_survive_a_restart(self):
        # The limitation stays: when nothing could be written and the process is gone, there is
        # nothing on disk to recover the removal from.
        with both_failing():
            with self.assertRaises(OSError):
                self.scope.remove(A)
        self.assertTrue(self.reopen().allows(A))

    def test_unknown_names_and_a_repeated_successful_revocation_are_no_ops(self):
        self.scope.remove(A)  # revoked and saved
        with both_failing():
            with (
                mock.patch.object(membership, "_persist_list", wraps=no_write) as saved,
                mock.patch.object(membership, "_append_line", wraps=no_append) as appended,
            ):
                self.scope.remove(A)  # asking again for a saved removal does nothing
                self.scope.remove("not-a-library")
        saved.assert_not_called()
        appended.assert_not_called()
        self.assertEqual(self.reopen().snapshot(), (B, C))

    def test_another_pending_removal_is_not_dropped(self):
        with list_failing():
            with self.assertRaises(OSError):
                self.scope.remove(B)  # recorded, list not rewritten
        self.assertEqual(self.scope.pending_revocations, (B,))
        with both_failing():
            with self.assertRaises(OSError):
                self.scope.remove(A)
        self.assertEqual(self.scope.pending_revocations, (B,))
        self.scope.remove(A)  # the retry rewrites the list for both
        self.assertEqual(self.scope.pending_revocations, ())
        self.assertEqual(self.reopen().snapshot(), (C,))

    def test_re_adding_after_a_retried_removal_still_needs_persistence(self):
        with both_failing():
            with self.assertRaises(OSError):
                self.scope.remove(A)
        self.scope.remove(A)
        with both_failing():
            with self.assertRaises(OSError):
                self.scope.add(A)
        self.assertFalse(self.reopen().allows(A))
        self.reopen().add(A)
        self.assertEqual(self.reopen().snapshot(), (A, B, C))

    def test_re_adding_after_a_failed_persistency_does_not_need_a_retry_first(self):
        # The removal never reached disk, so there is nothing to withdraw: the re-add is ordinary.
        with both_failing():
            with self.assertRaises(OSError):
                self.scope.remove(A)
        self.scope.add(A)
        self.assertEqual(self.scope.snapshot(), (A, B, C))
        self.assertEqual(self.reopen().snapshot(), (A, B, C))
