"""LL #57: a failed add must not change the queryable membership (original synthetic data)."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from membership import Scope


def _failed(target):
    """Make one storage operation fail without touching a real file."""
    return mock.patch.object(Path, target, side_effect=OSError("synthetic storage failure"))


class MembershipFailure(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.state = self.dir / "members.json"
        self.approved = ["west", "east"]
        self.scope = Scope(self.approved, self.state)
        self.scope.add("west")
        self.saved = self.state.read_bytes()

    def assertOnlyWest(self, scope):
        self.assertEqual(scope.snapshot(), ("west",))
        self.assertFalse(scope.allows("east"))
        self.assertTrue(scope.allows("west"))

    def test_failed_replace_keeps_east_out_in_current_process_and_after_reopen(self):
        with _failed("replace"):
            with self.assertRaises(OSError):
                self.scope.add("east")
        self.assertOnlyWest(self.scope)
        self.assertOnlyWest(Scope(self.approved, self.state))
        self.assertEqual(self.state.read_bytes(), self.saved)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["members.json"])

    def test_failed_temp_write_keeps_saved_membership(self):
        with _failed("write_text"):
            with self.assertRaises(OSError):
                self.scope.add("east")
        self.assertOnlyWest(self.scope)
        self.assertOnlyWest(Scope(self.approved, self.state))
        self.assertEqual(self.state.read_bytes(), self.saved)

    def test_failed_add_does_not_restore_a_removed_library(self):
        self.scope.remove("west")
        self.assertEqual(self.scope.snapshot(), ())
        with _failed("replace"):
            with self.assertRaises(OSError):
                self.scope.add("west")
        self.assertEqual(self.scope.snapshot(), ())
        self.assertEqual(Scope(self.approved, self.state).snapshot(), ())

    def test_failed_add_of_existing_member_is_reported_without_change(self):
        with _failed("replace"):
            with self.assertRaises(OSError):
                self.scope.add("west")
        self.assertOnlyWest(Scope(self.approved, self.state))

    def test_add_succeeds_after_storage_recovers(self):
        with _failed("replace"):
            with self.assertRaises(OSError):
                self.scope.add("east")
        self.scope.add("east")
        self.assertEqual(self.scope.snapshot(), ("east", "west"))
        self.assertEqual(Scope(self.approved, self.state).snapshot(), ("east", "west"))

    def test_unapproved_and_stale_allowlist_still_apply_after_failure(self):
        with _failed("replace"):
            with self.assertRaises(OSError):
                self.scope.add("east")
        with self.assertRaises(PermissionError):
            self.scope.add("other")
        self.assertEqual(Scope(["west"], self.state).snapshot(), ("west",))
        self.assertFalse(Scope(["west"], self.state).allows("east"))
