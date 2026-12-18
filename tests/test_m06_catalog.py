"""MAC-DAY-1218 M06 (LL #59): the CLI must finish when the source catalog paginates wrongly.

A counting stand-in replaces the service; nothing listens on a port. ``Bounded`` stops a run that
asks for the catalog more than ``LIMIT`` times, so a missing progress check is shown without a
real endless loop.
"""

import copy
import unittest

from query import QueryError, query

LIBRARY = "00000000-0000-0000-0000-000000000a06"
ROOT = f"/v1/libraries/{LIBRARY}"
SOURCE = "00000000-0000-0000-0000-00000000bb06"
OTHER = "00000000-0000-0000-0000-00000000cc07"
DIGEST = "a" * 64
CANARY = "synthetic-private-canary"
LIMIT = 40


class Bounded(Exception):
    """The stand-in was asked for the catalog more often than any correct run needs."""


def record(source=SOURCE, **changes):
    return {"id": source, "version": 1, "sha256": DIGEST} | changes


def reference():
    return {
        "library_id": LIBRARY,
        "source_id": SOURCE,
        "version": 1,
        "content_sha256": DIGEST,
        "start_line": 2,
        "end_line": 2,
    }


def hit(rank, refs=(), filename="01-notes.md"):
    return {
        "hit_id": f"qmd:{rank}",
        "original_rank": rank,
        "score": {"value": 1.0, "semantics": "bm25"},
        "title": "Notes",
        "snippet": "marker",
        "document": {"filename": filename, "start_line": 1, "end_line": 9},
        "mapping_status": "mapped" if refs else "missing",
        "source_refs": list(refs),
    }


PAGE = f"# Notes\n\nThe beacon color: amber. [[src:{SOURCE}#L2]]\n"


class Service:
    """Answers the routes the companion uses and counts the catalog requests."""

    def __init__(self, hits, pages=None, article=PAGE):
        self.hits = hits
        self.pages = (
            pages
            if pages is not None
            else [{"offset": 0, "page": {"items": [record()], "next_offset": None}}]
        )
        self.article = article
        self.catalog_calls = 0
        self.wiki_reads = []
        self.resolves = 0

    def __call__(self, path, data=None, text=False):
        if path.endswith("/search"):
            return {"hits": self.hits}
        if "/sources?limit=100&offset=" in path:
            self.catalog_calls += 1
            if self.catalog_calls > LIMIT:
                raise Bounded(f"catalog requested {self.catalog_calls} times")
            offset = int(path.rsplit("=", 1)[1])
            page = next((p for p in self.pages if p.get("offset", 0) == offset), None)
            return copy.deepcopy(page["page"]) if page else {"items": [], "next_offset": None}
        if "/sources/resolve" in path:
            self.resolves += 1
            sent = data["source_ref"]
            return dict(
                sent,
                library_id=LIBRARY,
                status="resolved",
                content_hash_verified=True,
                text="The beacon color: amber.",
            )
        if "/wiki/" in path:
            self.wiki_reads.append(path.rsplit("/", 1)[1])
            return self.article
        raise AssertionError(path)


def run(service, supports=lambda text: text == "The beacon color: amber."):
    return query(service, LIBRARY, "marker", supports)


def refused(service):
    try:
        run(service)
    except QueryError as failure:
        assert str(failure) == failure.kind == "request-failed"
        assert CANARY not in str(failure) and failure.__cause__ is None
        return failure.kind
    except Bounded as runaway:
        raise AssertionError(f"the catalog was requested {runaway} : the run does not finish") from runaway
    raise AssertionError("the malformed reply was accepted")


class Catalog(unittest.TestCase):
    def test_a_hit_found_after_two_catalog_pages(self):
        service = Service(
            [hit(1)],
            pages=[
                {"offset": 0, "page": {"items": [record(OTHER)], "next_offset": 100}},
                {"offset": 100, "page": {"items": [record()], "next_offset": None}},
            ],
        )
        found = run(service)
        self.assertEqual((found["path"], found["reference"]["source_id"]), ("page", SOURCE))
        self.assertEqual(service.catalog_calls, 2)

    def test_the_catalog_is_loaded_once_and_a_page_is_read_once(self):
        service = Service(
            [hit(1), hit(2), hit(3)],
            pages=[
                {"offset": 0, "page": {"items": [record()], "next_offset": 7}},
                {"offset": 7, "page": {"items": [record(OTHER)], "next_offset": None}},
            ],
        )
        self.assertEqual(run(service)["path"], "page")
        self.assertEqual((service.catalog_calls, service.wiki_reads), (2, ["01-notes.md"]))

    def test_an_empty_catalog_counts_as_loaded(self):
        empty = [{"offset": 0, "page": {"items": [], "next_offset": None}}]
        service = Service([hit(1), hit(2)], pages=empty, article=f"# Notes\n\nNothing. [[src:{SOURCE}#L2]]\n")
        self.assertEqual(run(service), {"path": "insufficient", "reference": None})
        self.assertEqual(service.catalog_calls, 1)

    def test_a_snippet_hit_reads_no_catalog_and_every_reference_is_checked_again(self):
        service = Service([hit(1, [reference()]), hit(2, [reference()])])
        self.assertEqual(run(service)["path"], "snippet")
        self.assertEqual((service.catalog_calls, service.resolves, service.wiki_reads), (0, 1, []))
        service = Service([hit(1), hit(2)])
        self.assertEqual(run(service)["path"], "page")
        self.assertEqual(service.resolves, 1)  # the second hit reuses the page and rechecks its one reference

    def test_a_page_without_citations_reads_no_catalog(self):
        service = Service([hit(1)], article="# Notes\n\nNo citation here.\n")
        self.assertEqual(run(service), {"path": "insufficient", "reference": None})
        self.assertEqual(service.catalog_calls, 0)


class MalformedCatalog(unittest.TestCase):
    def pages(self, *pages):
        return [{"offset": offset, "page": page} for offset, page in pages]

    def test_an_offset_that_does_not_move_forward_ends_the_query(self):
        # Before the fix this asked for the catalog without end; the stand-in stops it at LIMIT.
        for pages in [
            self.pages((0, {"items": [record()], "next_offset": 0})),
            self.pages(
                (0, {"items": [record()], "next_offset": 100}),
                (100, {"items": [record(OTHER)], "next_offset": 0}),
            ),
            self.pages(
                (0, {"items": [record()], "next_offset": 100}),
                (100, {"items": [record(OTHER)], "next_offset": 100}),
            ),
        ]:
            with self.subTest(pages=[p["page"]["next_offset"] for p in pages]):
                service = Service([hit(1)], pages=pages)
                self.assertEqual(refused(service), "request-failed")
                self.assertLessEqual(service.catalog_calls, 3)

    def test_an_offset_that_is_not_a_plain_integer_is_refused(self):
        for bad in [True, False, "100", 1.0, -1, [100], {"offset": 100}]:
            with self.subTest(next_offset=bad):
                service = Service([hit(1)], pages=self.pages((0, {"items": [record()], "next_offset": bad})))
                self.assertEqual(refused(service), "request-failed")

    def test_a_page_that_is_not_a_page_is_refused(self):
        for page in [
            None,
            [],
            CANARY,
            {"items": [record()]},
            {"next_offset": None},
            {"items": CANARY, "next_offset": None},
            {"items": {"id": 1}, "next_offset": None},
        ]:
            with self.subTest(page=page):
                service = Service([hit(1)], pages=self.pages((0, page)))
                self.assertEqual(refused(service), "request-failed")

    def test_a_record_that_is_not_a_catalog_record_is_refused(self):
        for bad in [
            None,
            CANARY,
            {"version": 1, "sha256": DIGEST},
            record(id=""),
            record(id=5),
            record(version=True),
            record(version=0),
            record(version="1"),
            record(sha256="a" * 63),
            record(sha256="A" * 64),
            record(sha256=5),
        ]:
            with self.subTest(record=bad):
                service = Service(
                    [hit(1)], pages=self.pages((0, {"items": [record(OTHER), bad], "next_offset": None}))
                )
                self.assertEqual(refused(service), "request-failed")

    def test_a_repeated_identifier_is_refused_instead_of_overwritten(self):
        for pages in [
            self.pages((0, {"items": [record(), record(version=2)], "next_offset": None})),
            self.pages(
                (0, {"items": [record()], "next_offset": 3}),
                (3, {"items": [record(version=2)], "next_offset": None}),
            ),
        ]:
            with self.subTest(pages=len(pages)):
                self.assertEqual(refused(Service([hit(1)], pages=pages)), "request-failed")

    def test_an_empty_page_may_not_point_to_a_next_one(self):
        service = Service([hit(1)], pages=self.pages((0, {"items": [], "next_offset": 5})))
        self.assertEqual(refused(service), "request-failed")

    def test_a_request_that_fails_keeps_its_own_kind(self):
        class Down(Service):
            def __call__(self, path, data=None, text=False):
                if "/sources?limit" in path:
                    raise QueryError("runtime-unavailable", 503)
                return Service.__call__(self, path, data, text)

        with self.assertRaises(QueryError) as raised:
            run(Down([hit(1)]))
        self.assertEqual((raised.exception.kind, raised.exception.status), ("runtime-unavailable", 503))
