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


class Venue(unittest.TestCase):
    def test_scope_and_claim(self):
        from evidence import locate
        from membership import Source

        north = Source("North", "guide.md", 3, "项目清单\n纸鸢展的场地编号是 H72。\n开放日为周六。\n")
        other = Source("Other", "guide.md", 9, "场地清单\nH72 所在园区是石门。\n")
        good, wrong = north.ref(2), north.ref(3)
        self.assertEqual(
            good["content_sha256"], "be469fbc30808e37e7107d79d5da3bfb3ad17d5a48ed1c4c8b9ae74a20ae56a2"
        )
        docs = {x.ref(1)["source_id"]: x for x in (other, north)}
        for case, hits, page, path in [
            ("LL01", [wrong, good], [], "snippet"),
            ("LL02", [], [good, wrong], "page"),
            ("LL03", [wrong], [wrong, good], "page"),
            ("LL04", [], [wrong, other.ref(2)], "insufficient"),
            ("LL05", [], [other.ref(2), wrong], "insufficient"),
            ("LL06", [], [dict(good, version=2), wrong], "insufficient"),
            ("LL07", [], [dict(good, content_sha256="0" * 64), wrong], "insufficient"),
            ("LL08", [], [dict(good, start_line=33, end_line=33), wrong], "insufficient"),
        ]:
            with self.subTest(case=case):
                found = locate("纸鸢展在哪个场地？", "North", docs, hits, page)
                self.assertEqual(found, (path, None, None) if path == "insufficient" else (path, "H72", good))

    def test_order_target_and_abstention(self):
        from evidence import locate
        from membership import Source

        source = Source("North", "guide.md", 4, "灯展的场地编号是 A17。\n纸鸢展的场地编号是 B42。")
        a, b = source.ref(1), source.ref(2)
        for rows in [[a, b], [b, a]]:
            for target, number, ref in [("灯展", "A17", a), ("纸鸢展", "B42", b), ("船展", None, None)]:
                with self.subTest(first=rows[0]["start_line"], target=target):
                    result = locate(target + "在哪个场地？", "North", {a["source_id"]: source}, rows, [])
                    self.assertEqual(result, ("snippet" if number else "insufficient", number, ref))
