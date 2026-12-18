import unittest

from reliability import supports_fact, valid
from test_mac_acceptance import ref


class Trust(unittest.TestCase):
    def test_bad(self):
        self.assertTrue(valid(ref(1)))
        for arg in [
            dict(version=0),
            dict(start_line=0),
            dict(end_line=3),
            dict(version=True),
            dict(content_sha256="9"),
            dict(end_line=404),
            dict(source_id="x"),
        ]:
            self.assertFalse(valid(ref(1, **arg)))

    def test_support(self):
        self.assertTrue(supports_fact("beacon", "beacon color: amber"))
        for bad in [
            "no beacon color: amber",
            "beacon color: unknown",
            "lantern color: violet",
            "beacon color: amber\nnot true",
            "beacon not color: amber",
        ]:
            self.assertFalse(supports_fact("beacon", bad))
