import unittest

from evidence import choose_ref

LIBRARY = "00000000-0000-0000-0000-000000000001"
OTHER_LIBRARY = "00000000-0000-0000-0000-000000000002"
D = "a" * 64


def ref(source, **changes):
    return (
        dict(
            library_id=LIBRARY,
            source_id="00000000-0000-0000-0000-" + str(source).zfill(12),
            version=1,
            content_sha256=D,
            start_line=4,
            end_line=5,
        )
        | changes
    )


def result(reference, **changes):
    return reference | dict(status="resolved", content_hash_verified=True, text="synthetic support") | changes


def supports(text):
    return text == "synthetic support"


class MacAcceptance(unittest.TestCase):
    def choose(self, snippets, page, responses, predicate=supports):
        self.seen = []

        def resolve(item):
            self.seen.append(item)
            return responses.get(item["source_id"])

        return choose_ref(LIBRARY, {"source_refs": snippets}, page, resolve, predicate)

    def test_only_unrelated_knowledge(self):
        item = ref(10)
        self.assertIsNone(
            self.choose([], [item], {item["source_id"]: result(item, text="unrelated but intact")})
        )

    def test_cross_library_not_sent_to_resolver(self):
        foreign, good = ref(10, library_id=OTHER_LIBRARY), ref(11)
        self.assertIs(self.choose([foreign], [good], {good["source_id"]: result(good)}), good)
        self.assertEqual(self.seen, [good])

    def test_stale_version_digest_and_coverage(self):
        for change in (
            {"version": 2},
            {"content_sha256": "b" * 64},
            {"start_line": 3},
            {"end_line": 7},
            {"source_id": ref(12)["source_id"]},
            {"library_id": OTHER_LIBRARY},
            {"version": True},
        ):
            with self.subTest(change=change):
                stale, good = ref(10), ref(11)
                self.assertIs(
                    self.choose(
                        [stale],
                        [good],
                        {
                            stale["source_id"]: result(stale, **change),
                            good["source_id"]: result(good),
                        },
                    ),
                    good,
                )
                self.assertEqual(self.seen, [stale, good])

    def test_snippet_priority_and_first_match(self):
        first, second, page = ref(10), ref(11), ref(12)
        self.assertIs(
            self.choose([first, second], [page], {i["source_id"]: result(i) for i in (first, second, page)}),
            first,
        )
        self.assertEqual(self.seen, [first])

    def test_missing_or_unverified_resolution(self):
        for invalid in (None, {"status": "resolved"}, "synthetic support"):
            with self.subTest(invalid=invalid):
                item = ref(10)
                self.assertIsNone(self.choose([item], [], {item["source_id"]: invalid}))
        item = ref(10)
        for change in ({"content_hash_verified": 1}, {"status": "failed"}, {"text": None}):
            self.assertIsNone(self.choose([item], [], {item["source_id"]: result(item, **change)}))

    def test_truthy_predicate_is_insufficient(self):
        item = ref(10)
        self.assertIsNone(self.choose([], [item], {item["source_id"]: result(item)}, lambda _: 1))
