import unittest

from evidence import choose_ref


def reference(source_id, library_id="synthetic-library", **changes):
    return {
        "source_id": source_id,
        "library_id": library_id,
        "version": 1,
        "content_sha256": "a" * 64,
        "start_line": 1,
        "end_line": 2,
    } | changes


def resolved(ref, **changes):
    return ref | {"status": "resolved", "content_hash_verified": True, "text": "evidence"} | changes


class EvidenceTests(unittest.TestCase):
    def test_preserves_order_across_snippet_and_page(self):
        foreign = reference("foreign", "other")
        stale = reference("stale")
        unrelated = reference("unrelated")
        good = reference("good")
        never_read = reference("never-read")
        inspected = []
        results = {
            "stale": resolved(stale, version=2),
            "unrelated": resolved(unrelated, text="unrelated"),
            "good": resolved(good),
        }

        def resolve(ref):
            inspected.append(ref["source_id"])
            return results[ref["source_id"]]

        snippets = [foreign, stale, unrelated]
        page = [good, never_read]
        actual = choose_ref(
            "synthetic-library",
            {"source_refs": snippets},
            iter(page),
            resolve,
            lambda text: text == "evidence",
        )
        self.assertIs(actual, good)
        self.assertEqual(inspected, ["stale", "unrelated", "good"])
        self.assertEqual(snippets, [foreign, stale, unrelated])
        self.assertEqual(page, [good, never_read])

    def test_incomplete_and_wrong_type_candidates_never_resolve(self):
        incomplete = reference("incomplete")
        del incomplete["content_sha256"]
        wrong_type = reference("wrong-type", version=True)

        def unexpected(_):
            self.fail("invalid reference reached the resolver")

        self.assertIsNone(
            choose_ref(
                "synthetic-library",
                {"source_refs": [None, incomplete, wrong_type]},
                [],
                unexpected,
                unexpected,
            )
        )

    def test_evidence_callback_requires_actual_verified_text(self):
        ref = reference("source")

        def unexpected(_):
            self.fail("invalid resolver result reached the evidence callback")

        for result in (
            None,
            [],
            {"status": "resolved"},
            resolved(ref, text=4),
            resolved(ref, content_hash_verified=1),
            resolved(ref, start_line=True),
        ):
            with self.subTest(result=result):
                self.assertIsNone(
                    choose_ref(
                        "synthetic-library",
                        {"source_refs": []},
                        [ref],
                        lambda _, result=result: result,
                        unexpected,
                    )
                )

    def test_empty_paths_and_indeterminate_support(self):
        ref = reference("source")
        self.assertIsNone(choose_ref("synthetic-library", {}, [], resolved, lambda _: True))
        self.assertIsNone(
            choose_ref(
                "synthetic-library",
                {"source_refs": [ref]},
                [],
                resolved,
                lambda _: 1,
            )
        )
