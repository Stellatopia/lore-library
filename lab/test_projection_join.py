"""A replacement never revives an old derivative, even with an intact path."""

import unittest

from reader_entry import solve as publish
from recovery_entry import solve as project


class PublishAfterRewrite(unittest.TestCase):
    def test_visible_paths_are_insufficient_to_publish(self):
        public = {
            "readers": ["reader", "peer"],
            "excluded": [],
            "removed": False,
            "applicable": True,
            "available": True,
        }
        snapshot = {
            "actor": "reader",
            "basis": {
                "withdrawn": public | {"removed": True},
                "corrected": public,
                "other": public,
            },
            "links": {"report": ["withdrawn"], "analysis": ["report", "other"], "edge": ["other"]},
            "kinds": {"report": "wiki", "analysis": "analysis", "edge": "edge"},
            "updates": [["report", ["corrected"]]],
        }
        replay = {
            "revision": "new",
            "basis": snapshot["basis"],
            "actor": snapshot["actor"],
            "links": snapshot["links"] | dict(snapshot["updates"]),
            "budget": 0,
            "resume": None,
        }
        # A current graph alone has no evidence of which material was regenerated.
        self.assertIn("analysis", project(replay)["eligible"])
        self.assertEqual(publish(snapshot), ["edge", "report"])
        rewritten = snapshot | {"updates": snapshot["updates"] + [["analysis", ["report", "other"]]]}
        self.assertEqual(publish(rewritten), ["analysis", "edge", "report"])
        excluded = rewritten | {"basis": snapshot["basis"] | {"corrected": public | {"excluded": ["reader"]}}}
        self.assertEqual(publish(excluded), ["edge"])
        self.assertEqual(publish(excluded | {"actor": "peer"}), ["analysis", "edge", "report"])
        expired = rewritten | {"basis": snapshot["basis"] | {"corrected": public | {"applicable": False}}}
        self.assertEqual(publish(expired), ["edge"])
