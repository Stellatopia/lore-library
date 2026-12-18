"""LL #59: the query companion over synthetic loopback HTTP (original synthetic data only)."""

import contextlib
import hashlib
import io
import json
import socket
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

import query as companion

WEST = "00000000-0000-0000-0000-00000000aa01"
EAST = "00000000-0000-0000-0000-00000000bb02"
PAGE = "01-trail.md"
CANARY = "synthetic-private-detail-7f3a"  # must never reach the command output
MARKER = "quartzlookupmarker"


class Fake:
    """One synthetic library set behind real loopback HTTP. Records every request."""

    def __init__(self):
        self.lock = threading.Lock()
        self.seen = []
        self.failures = {}  # (method, suffix) -> (status, body, content type)
        self.hits = {}
        self.sources = {}
        self.pages = {}
        self.resolve_text = {}

    def add_library(self, library, color, cite_line):
        raw = ("# Canyon\nbeacon color: " + color + "\naltitude: 812\n").encode()
        digest = hashlib.sha256(raw).hexdigest()
        source = uuid.UUID(int=UUID(library).int + 1)
        source_id = str(source)
        self.sources[library] = {
            "items": [{"id": source_id, "version": 1, "sha256": digest}],
            "text": raw.decode().split("\n"),
        }
        self.pages[library] = f"# Trail\n\n{cite_line} {color} signal [[src:{source_id}#L2]]\n\n{MARKER}\n"
        self.resolve_text[library] = {source_id: "beacon color: " + color}

    def ref(self, library, **changes):
        item = self.sources[library]["items"][0]
        return (
            dict(
                library_id=library,
                source_id=item["id"],
                version=1,
                filename="trail.md",
                start_line=2,
                end_line=2,
                content_sha256=item["sha256"],
            )
            | changes
        )

    def hit(self, library, rank, refs, line=5):
        return {
            "hit_id": f"qmd:{rank}",
            "original_rank": rank,
            "score": {"value": 1.0 / rank, "semantics": "bm25"},
            "title": "Trail",
            "snippet": "quartzlookupmarker",
            "document": {"filename": PAGE, "start_line": line, "end_line": line},
            "mapping_status": "mapped" if refs else "missing",
            "source_refs": refs,
        }

    def answer(self, method, path, body):
        """(status, content type, payload) for one request, or None to fall through as not found."""
        with self.lock:
            self.seen.append((method, path))
        for (failed_method, suffix), failure in self.failures.items():
            if method == failed_method and path.endswith(suffix):
                return failure
        parts = path.split("/")
        library = parts[3]
        if method == "POST" and path.endswith("/search"):
            return (
                200,
                "application/json",
                json.dumps(
                    {"query": "synthetic", "engine": "qmd", "mode": "bm25", "hits": self.hits[library]}
                ),
            )
        if method == "GET" and path.endswith("/sources?limit=100&offset=0"):
            return (
                200,
                "application/json",
                json.dumps({"items": self.sources[library]["items"], "next_offset": None}),
            )
        if method == "GET" and path.endswith("/wiki/" + PAGE):
            return 200, "text/markdown", self.pages[library]
        if method == "POST" and path.endswith("/sources/resolve"):
            sent = body["source_ref"]
            known = self.sources[library]["items"][0]
            if (
                sent["source_id"] == known["id"]
                and sent["version"] == 1
                and sent["content_sha256"] == known["sha256"]
            ):
                text = self.resolve_text[library].get(sent["source_id"])
                if text is not None and sent["start_line"] == sent["end_line"] == 2:
                    return (
                        200,
                        "application/json",
                        json.dumps(
                            sent
                            | {
                                "library_id": library,
                                "status": "resolved",
                                "content_hash_verified": True,
                                "text": text,
                            }
                        ),
                    )
            return 200, "application/json", json.dumps({"status": "failed", "error": "synthetic"})
        return None


class Handler(BaseHTTPRequestHandler):
    fake = None

    def log_message(self, *args):
        pass

    def _serve(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        self.fake = self.server.fake
        reply = self.fake.answer(self.command, self.path, body)
        if reply is None:
            reply = (404, "application/problem+json", json.dumps({"type": "urn:lorelibrary:problem:x"}))
        status, kind, payload = reply
        data = payload.encode() if isinstance(payload, str) else payload
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _serve


class QueryCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.fake = Fake()
        self.server.fake = self.fake
        self.fake.add_library(WEST, "amber", "Amber beacon")
        self.fake.add_library(EAST, "violet", "Violet beacon")

    def run_cli(self, library=WEST, terms=MARKER, subject="beacon", port=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = companion.main(
                [str(port if port is not None else self.server.server_address[1]), library, terms, subject]
            )
        self.assertNotIn(CANARY, out.getvalue())
        return code, json.loads(out.getvalue())

    def count(self, suffix):
        return sum(1 for _, path in self.fake.seen if path.endswith(suffix))

    # The seven requested cases -------------------------------------------------

    def test_duplicate_hits_read_the_page_once(self):
        none = self.fake.hit(WEST, 1, [])
        self.fake.hits[WEST] = [none, self.fake.hit(WEST, 2, []), self.fake.hit(WEST, 3, [], line=7)]
        code, result = self.run_cli()
        self.assertEqual((code, result["path"]), (0, "page"))
        self.assertEqual(self.count("/wiki/" + PAGE), 1)
        self.assertEqual(self.count("/sources?limit=100&offset=0"), 1)
        self.assertEqual(result["text"], "beacon color: amber")

    def test_true_empty_result_is_not_insufficient_evidence(self):
        self.fake.hits[WEST] = []
        self.assertEqual(self.run_cli(), (0, {"path": "empty", "reference": None}))
        self.assertEqual(len(self.fake.seen), 1)  # only the search: nothing is read for no hits

    def test_snippet_path_reads_no_page(self):
        good = self.fake.ref(WEST)
        self.fake.hits[WEST] = [self.fake.hit(WEST, 1, [good])]
        code, result = self.run_cli()
        self.assertEqual((code, result["path"], result["reference"]), (0, "snippet", good))
        self.assertEqual(self.count("/wiki/" + PAGE), 0)

    def test_page_path_returns_the_supporting_line_and_number(self):
        self.fake.hits[WEST] = [self.fake.hit(WEST, 1, [])]
        code, result = self.run_cli()
        reference = result["reference"]
        self.assertEqual(code, 0)
        self.assertEqual((reference["start_line"], reference["end_line"], reference["version"]), (2, 2, 1))
        self.assertEqual(reference["source_id"], self.fake.sources[WEST]["items"][0]["id"])
        self.assertEqual(reference["content_sha256"], self.fake.sources[WEST]["items"][0]["sha256"])
        self.assertEqual(result["text"], "beacon color: amber")

    def test_missing_or_stale_index_is_a_distinct_failure(self):
        self.fake.failures[("POST", "/search")] = (
            409,
            "application/problem+json",
            json.dumps({"type": "urn:lorelibrary:problem:index-missing", "detail": CANARY}),
        )
        self.assertEqual(self.run_cli(), (2, {"error": "index-missing", "http_status": 409}))

    def test_unavailable_service_is_a_distinct_failure(self):
        self.fake.failures[("POST", "/search")] = (
            503,
            "application/problem+json",
            json.dumps({"type": "urn:lorelibrary:problem:runtime-unavailable", "trace": CANARY}),
        )
        self.assertEqual(self.run_cli(), (3, {"error": "runtime-unavailable", "http_status": 503}))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed = probe.getsockname()[1]  # a port nobody listens on
        code, result = self.run_cli(port=closed)
        self.assertEqual((code, result), (3, {"error": "service-unreachable", "http_status": None}))

    def test_other_conflicts_fail_without_leaking_the_body(self):
        for status, body in [
            (409, json.dumps({"type": "urn:lorelibrary:problem:library-archived", "detail": CANARY})),
            (404, json.dumps({"type": "urn:lorelibrary:problem:library-not-found", "detail": CANARY})),
            (422, json.dumps({"type": "urn:lorelibrary:problem:invalid-input", "detail": CANARY})),
            (500, "<html>" + CANARY + "</html>"),
            (502, CANARY),
        ]:
            with self.subTest(status=status):
                self.fake.failures[("POST", "/search")] = (status, "application/problem+json", body)
                self.assertEqual(self.run_cli(), (4, {"error": "request-failed", "http_status": status}))

    # Boundaries ----------------------------------------------------------------

    def test_original_rank_is_kept(self):
        weak = self.fake.hit(WEST, 1, [])  # no snippet evidence, page supports
        strong = self.fake.hit(WEST, 2, [self.fake.ref(WEST)])
        for order, expected in [([weak, strong], "page"), ([strong, weak], "snippet")]:  # the first hit wins
            with self.subTest(order=[h["hit_id"] for h in order]):
                self.fake.seen.clear()
                self.fake.hits[WEST] = order
                self.assertEqual(self.run_cli()[1]["path"], expected)

    def test_same_page_name_in_another_library_is_not_reused_or_mixed(self):
        foreign = self.fake.ref(EAST)
        self.fake.hits[WEST] = [self.fake.hit(WEST, 1, [foreign])]  # east's reference inside west
        self.fake.hits[EAST] = [self.fake.hit(EAST, 1, [])]
        self.assertEqual(self.run_cli(WEST)[1]["text"], "beacon color: amber")
        self.assertEqual(self.count("/sources/resolve"), 1)  # the east reference was never resolved
        self.assertEqual(self.run_cli(EAST)[1]["text"], "beacon color: violet")
        self.assertEqual(self.count(f"/{WEST}/wiki/" + PAGE), 1)
        self.assertEqual(self.count(f"/{EAST}/wiki/" + PAGE), 1)

    def test_evidence_decisions_are_not_cached_within_or_across_queries(self):
        shared = self.fake.ref(WEST)
        self.fake.hits[WEST] = [
            self.fake.hit(WEST, 1, [self.fake.ref(WEST)]),
            self.fake.hit(WEST, 2, [shared]),
        ]
        self.run_cli()
        self.assertEqual(self.count("/sources/resolve"), 1)
        self.fake.resolve_text[WEST].clear()  # the original no longer supports anything
        self.assertEqual(self.run_cli(), (0, {"path": "insufficient", "reference": None}))
        # Second query: each of the two hits resolves its snippet reference and then the page citation.
        self.assertEqual(self.count("/sources/resolve"), 5)

    def test_page_is_requested_again_by_a_later_query_so_access_stays_with_the_service(self):
        self.fake.hits[WEST] = [self.fake.hit(WEST, 1, []), self.fake.hit(WEST, 2, [])]
        self.run_cli()
        self.run_cli()
        self.assertEqual(self.count("/wiki/" + PAGE), 2)
        self.fake.failures[("GET", "/wiki/" + PAGE)] = (
            404,
            "application/problem+json",
            json.dumps({"type": "urn:lorelibrary:problem:wiki-not-found", "detail": CANARY}),
        )
        self.assertEqual(self.run_cli(), (4, {"error": "request-failed", "http_status": 404}))

    def test_unreadable_hits_keep_later_ranks_and_bad_replies_fail(self):
        bad = self.fake.hit(WEST, 1, [])
        bad["document"] = "not-a-document"
        self.fake.hits[WEST] = [bad, {"no": "document"}, self.fake.hit(WEST, 3, [self.fake.ref(WEST)])]
        self.assertEqual(self.run_cli()[1]["path"], "snippet")
        for reply in ('{"hits": "not-a-list"}', "<html>" + CANARY, ""):
            with self.subTest(reply=reply):
                self.fake.failures[("POST", "/search")] = (200, "application/json", reply)
                self.assertEqual(self.run_cli()[1]["error"], "request-failed")

    def test_real_command_process_exits_nonzero_without_the_body(self):
        import os
        import subprocess
        import sys
        from pathlib import Path

        self.fake.failures[("POST", "/search")] = (
            409,
            "application/problem+json",
            json.dumps({"type": "urn:lorelibrary:problem:index-missing", "detail": CANARY}),
        )
        port = self.server.server_address[1]
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        for subject, expected in [("beacon", 2), ("lantern", 2)]:
            with self.subTest(subject=subject):
                run = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(Path(__file__).with_name("query.py")),
                        str(port),
                        WEST,
                        MARKER,
                        subject,
                    ],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=60,
                    check=False,
                )
                self.assertEqual(run.returncode, expected)
                self.assertEqual(json.loads(run.stdout), {"error": "index-missing", "http_status": 409})
                self.assertEqual(run.stderr, "")
                self.assertNotIn(CANARY, run.stdout + run.stderr)
        self.fake.failures.clear()
        self.fake.hits[WEST] = []
        run = subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(__file__).with_name("query.py")),
                str(port),
                WEST,
                MARKER,
                "beacon",
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        self.assertEqual((run.returncode, json.loads(run.stdout)), (0, {"path": "empty", "reference": None}))

    def test_classification_by_status_alone(self):
        self.assertEqual(companion.classify(409, b""), "index-missing")
        self.assertEqual(companion.classify(503, b""), "runtime-unavailable")
        self.assertEqual(companion.classify(500, b""), "request-failed")
        self.assertEqual(
            companion.classify(200, json.dumps({"type": "urn:x:index-missing"}).encode()), "request-failed"
        )

    def test_query_helper_reports_a_malformed_library_as_a_failure(self):
        request = lambda *args, **kwargs: None  # noqa: E731
        for library in ("not-a-uuid", None, 5, [WEST]):
            with self.subTest(library=library), self.assertRaises(companion.QueryError):
                companion.query(request, library, MARKER, lambda text: False)
