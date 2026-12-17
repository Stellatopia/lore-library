"""Read-only companion to the served LoreLibrary v1 API."""

import argparse
import json
import sys
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

from page import answer
from reliability import supports_fact

# Exit codes. A failed request is never printed as a result.
EXIT_OK, EXIT_INDEX, EXIT_UNAVAILABLE, EXIT_FAILED = 0, 2, 3, 4
EXIT_BY_KIND = {
    "index-missing": EXIT_INDEX,
    "runtime-unavailable": EXIT_UNAVAILABLE,
    "service-unreachable": EXIT_UNAVAILABLE,
    "request-failed": EXIT_FAILED,
}
UNAVAILABLE_TYPES = ("runtime-", "persistence-", "commit-")
PROBLEM_TYPE = "urn:lorelibrary:problem:"
MAX_ERROR_BYTES = 65536


class QueryError(Exception):
    """A request did not produce a usable response.

    ``kind`` is one of the fixed categories in EXIT_BY_KIND. Response bodies are classified and
    discarded: no text from the service is kept or printed.
    """

    def __init__(self, kind, status=None):
        if kind not in EXIT_BY_KIND:
            raise ValueError("unknown error kind")
        self.kind = kind
        self.status = status
        super().__init__(kind)

    def report(self):
        return {"error": self.kind, "http_status": self.status}


def classify(status, body):
    """Category of one failed HTTP response, from its status and, when readable, its problem type."""
    try:
        problem = json.loads(body)
        type_ = problem["type"] if isinstance(problem, dict) else None
    except (ValueError, TypeError, UnicodeDecodeError):
        type_ = None
    if isinstance(type_, str) and type_.startswith(PROBLEM_TYPE):
        name = type_[len(PROBLEM_TYPE) :]
        if name.isascii() and name.replace("-", "").isalnum():
            # A readable problem decides; only its two recoverable kinds are told apart.
            if name == "index-missing":
                return "index-missing"
            if name.startswith(UNAVAILABLE_TYPES):
                return "runtime-unavailable"
            return "request-failed"
    # No readable problem: the status alone decides.
    if status == 409:
        return "index-missing"
    if status == 503:
        return "runtime-unavailable"
    return "request-failed"


def query(request, library, terms, supports):
    """First verified reference that supports the question, in the engine's original order.

    ``request(path, data=None, text=False)`` must raise QueryError when a request fails.
    Page text is reused for one library and file name inside this call only. Authorization and
    evidence decisions are never reused: every reference is resolved again.
    """
    try:
        library = str(UUID(library))
    except (ValueError, AttributeError, TypeError):
        raise QueryError("request-failed") from None
    root = f"/v1/libraries/{library}"
    response = request(root + "/search", {"query": terms})
    hits = response["hits"] if isinstance(response, dict) and isinstance(response.get("hits"), list) else None
    if hits is None:
        raise QueryError("request-failed")
    if not hits:
        return {"path": "empty", "reference": None}

    meta = {}
    pages = {}

    def read(scope, name):
        if scope != library:
            raise QueryError("request-failed")
        # Page text is reused for this query only. A later query asks the service again, so the
        # service decides access each time; whether a reference is evidence is never reused.
        if not meta:  # the library's source catalog is loaded once, as before the change
            offset = 0
            while offset is not None:
                page = request(root + f"/sources?limit=100&offset={offset}")
                meta.update({r["id"]: r for r in page["items"]})
                offset = page["next_offset"]
        if name not in pages:
            pages[name] = request(root + "/wiki/" + name, text=True)
        return pages[name]

    verified = {}

    def resolve(ref):
        fields = ("source_id", "version", "start_line", "end_line", "content_sha256")
        resolved = request(root + "/sources/resolve", {"source_ref": {k: ref[k] for k in fields}})

        verified[id(ref)] = resolved
        return resolved

    for hit in hits:
        if not isinstance(hit, dict) or not isinstance(hit.get("document"), dict):
            continue  # an unreadable hit supports nothing; later hits keep their rank
        result = answer(library, hit, read, meta, resolve, supports)
        if result["reference"]:
            text = verified[id(result["reference"])].get("text")
            return dict(result, text=text)
    return {"path": "insufficient", "reference": None}


def fetch(port):
    """Request function for the loopback API. Failures become QueryError; bodies are not kept."""

    def request(path, data=None, text=False):
        req = Request(
            f"http://127.0.0.1:{port}" + path,
            json.dumps(data).encode() if data else None,
            {"Content-Type": "application/json"},
        )
        try:
            with urlopen(req, timeout=60) as response:
                return response.read().decode() if text else json.load(response)
        except HTTPError as failure:
            try:
                body = failure.read(MAX_ERROR_BYTES)
            except Exception:
                body = b""
            raise QueryError(classify(failure.code, body), failure.code) from None
        except (URLError, OSError, HTTPException, ValueError) as failure:
            # connection refused or timeout: the service did not answer; anything else is an
            # unusable reply. Nothing from it is shown.
            unreachable = isinstance(failure, URLError) or not isinstance(
                failure, (HTTPException, ValueError)
            )
            raise QueryError("service-unreachable" if unreachable else "request-failed") from None

    return request


def main(argv=None):
    cli = argparse.ArgumentParser()
    cli.add_argument("port", type=int)
    cli.add_argument("library", type=UUID)
    cli.add_argument("terms")
    cli.add_argument("subject", choices=["beacon", "lantern"])
    args = cli.parse_args(argv)
    try:
        result = query(
            fetch(args.port), str(args.library), args.terms, lambda text: supports_fact(args.subject, text)
        )
    except QueryError as failure:
        print(json.dumps(failure.report()))
        return EXIT_BY_KIND[failure.kind]
    print(json.dumps(result))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
