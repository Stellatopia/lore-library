"""LL #71: a removal survives a failed save; malformed state never admits; re-add is explicit.

Synthetic temporary files only. ``Path.replace`` is the failing step of the atomic replacement, as
in the first-batch tests; ``membership._append_line`` is the independent record of the intent.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import membership
from membership import Scope

WEST, EAST, NORTH = "west", "east", "north"
APPROVED = [WEST, EAST, NORTH]


def failing(step, *args, **kwargs):
    return mock.patch.object(step, *args, **kwargs, side_effect=OSError("synthetic storage failure"))


class Revocation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = self.dir / "members.json"
        self.scope = Scope(APPROVED, self.state)
        for name in APPROVED:
            self.scope.add(name)

    def reopen(self, approved=APPROVED):
        return Scope(approved, self.state)

    def test_failed_replacement_still_denies_after_restart_and_keeps_the_other_members(self):
        with failing(Path, "replace"):
            with self.assertRaises(OSError):
                self.scope.remove(EAST)
        self.assertEqual(self.scope.snapshot(), (NORTH, WEST))  # refused at once
        with failing(Path, "replace"):  # storage is still down: denied, and the list is not rewritten
            reopened = self.reopen()
        self.assertEqual(reopened.snapshot(), (NORTH, WEST))
        self.assertEqual(reopened.pending_revocations, (EAST,))
        # Storage is back: the next open rewrites the list and clears the record.
        recovered = self.reopen()
        self.assertEqual(recovered.snapshot(), (NORTH, WEST))
        self.assertEqual(recovered.pending_revocations, ())
        self.assertEqual(json.loads(self.state.read_text()), [NORTH, WEST])

    def test_recovery_interrupted_keeps_denying_until_it_can_finish(self):
        with failing(Path, "replace"):
            with self.assertRaises(OSError):
                self.scope.remove(EAST)  # the list is not replaced
        with failing(Path, "replace"):  # the recovery write is interrupted too: opening still works
            interrupted = self.reopen()
        self.assertFalse(interrupted.allows(EAST))
        self.assertEqual(interrupted.pending_revocations, (EAST,))
        self.assertEqual(self.reopen().snapshot(), (NORTH, WEST))  # finishes once storage answers

    def test_a_crash_between_intent_and_replacement_leaves_the_removal_in_force(self):
        with failing(membership, "_persist_list"):
            with self.assertRaises(OSError):
                self.scope.remove(EAST)
        self.assertFalse(self.reopen().allows(EAST))

    def test_total_storage_loss_is_reported_as_not_durable(self):
        with failing(membership, "_append_line"), failing(Path, "replace"):
            with self.assertRaises(OSError) as raised:
                self.scope.remove(EAST)
        self.assertFalse(self.scope.allows(EAST))  # refused in this process
        self.assertIn("only in this process", str(raised.exception))
        self.assertNotIn("recorded", str(raised.exception))

    def test_recorded_but_unwritten_removal_is_reported_as_durable(self):
        with failing(Path, "replace"):
            with self.assertRaises(OSError) as raised:
                self.scope.remove(EAST)
        self.assertIn("recorded", str(raised.exception))

    def test_repeated_revocation_writes_nothing_and_does_not_fail(self):
        self.scope.remove(EAST)
        with (
            mock.patch.object(membership, "_persist_list") as save,
            mock.patch.object(membership, "_append_line") as record,
        ):
            self.scope.remove(EAST)  # already out: no error, no I/O
            with failing(Path, "replace"):
                self.scope.remove(EAST)
        save.assert_not_called()
        record.assert_not_called()
        self.assertEqual(self.reopen().snapshot(), (NORTH, WEST))

    def test_explicit_re_add_uses_the_existing_authorized_path(self):
        with failing(Path, "replace"):
            with self.assertRaises(OSError):
                self.scope.remove(EAST)
        with failing(Path, "replace"):
            self.assertFalse(self.reopen().allows(EAST))  # denied while storage is down
        self.assertFalse(self.reopen().allows(EAST))  # and after it answers
        with self.assertRaises(PermissionError):
            self.reopen().add("other")
        with failing(Path, "replace"):  # the re-add cannot be saved: still out, now and after a restart
            with self.assertRaises(OSError):
                self.reopen().add(EAST)
        self.assertFalse(self.reopen().allows(EAST))
        restored = self.reopen()
        restored.add(EAST)
        self.assertEqual(restored.snapshot(), (EAST, NORTH, WEST))
        self.assertEqual(self.reopen().snapshot(), (EAST, NORTH, WEST))  # the record no longer revokes it

    def test_allowlist_still_bounds_a_saved_list_and_ignores_unknown_records(self):
        with failing(Path, "replace"):
            with self.assertRaises(OSError):
                self.scope.remove(EAST)
        with (self.dir / "members.revoked").open("a") as record:
            record.write(json.dumps({"west": True}) + "\n\n")  # garbage lines, not names
        self.assertEqual(self.reopen().snapshot(), (NORTH, WEST))
        self.assertEqual(Scope([EAST, NORTH], self.state).snapshot(), (NORTH,))
        self.assertFalse(Scope([EAST], self.state).allows(EAST))

    def test_malformed_saved_lists_admit_no_one(self):
        for content in ['{"west": true}', "null", "7", '"west"', '["west", 3]', '["", "west"]', '[["west"]]']:
            with self.subTest(content=content):
                self.state.write_text(content)
                self.assertEqual(Scope(APPROVED, self.state).snapshot(), ())

    def test_unreadable_saved_list_refuses_to_open(self):
        for content in ["", '["west",', "not json"]:
            with self.subTest(content=content):
                self.state.write_text(content)
                with self.assertRaises(ValueError):
                    Scope(APPROVED, self.state)

    def test_names_that_cannot_be_recorded_on_one_line_are_rejected(self):
        for approved in [["west\n"], [""], ["a\nb"], [3]]:
            with self.subTest(approved=approved):
                with self.assertRaises(ValueError):
                    Scope(approved, self.state)

    def test_without_persisted_state_nothing_is_written(self):
        scope = Scope(APPROVED)
        with tempfile.TemporaryDirectory() as tmp:
            scope.add(EAST)
            scope.remove(EAST)
            self.assertEqual(list(Path(tmp).iterdir()), [])  # no list and no record
            self.assertEqual(scope.pending_revocations, ())
            self.assertEqual(scope.snapshot(), ())  # nothing was ever persisted
