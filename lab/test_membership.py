import unittest

from membership import Scope


class Membership(unittest.TestCase):
    def test_revocation(self):
        s = Scope({"west", "east"})
        self.assertFalse(s.allows("west"))
        with self.assertRaises(PermissionError):
            s.add("other")
        s.add("west")
        self.assertTrue(s.allows("west"))
        s.remove("west")
        self.assertFalse(s.allows("west"))

    def test_same_filename(self):
        from membership import Source

        a, b = (Source(n, "guide.md", 1, "river") for n in ["west", "east"])
        self.assertNotEqual(a.ref(1)["source_id"], b.ref(1)["source_id"])
        for line in [0, 2, True]:
            with self.assertRaises((TypeError, ValueError, IndexError)):
                a.ref(line)
