"""Read-only companion to the served LoreLibrary v1 API."""

import argparse
import json
import re
import sys
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

from evidence import rule_pair
from page import answer, page_references
from query_hits import solve as usable_hits
from reliability import supports_fact, valid
from rule_answer import decide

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
MAX_CATALOG_PAGES = 1000  # one query never pages further than this through the source catalog
_SHA256 = re.compile(r"[0-9a-f]{64}")


class _Catalog(dict):
    """The library's source catalog: read on first use, at most once per query.

    It is needed only when a hit falls back to a whole page and that page cites something, so a
    snippet hit never asks for it. An empty catalog counts as read; so does one that was refused.
    """

    def __init__(self, load):
        super().__init__()
        self._load = load
        self._read = False

    def get(self, key, default=None):
        if not self._read:
            self._read = True  # set first: a failed or empty read is not repeated in this query
            self.update(self._load())
        return super().get(key, default)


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


def _problem_type(body):
    """The problem type a failed response names, or None when it cannot be read.

    Anything that stops the body from being read as one object with a string ``type`` gives None:
    not JSON, bytes that are not UTF-8, an empty body, another kind of value, a type that is not a
    string, or nesting too deep for the decoder. Nothing of the body is kept.
    """
    try:
        problem = json.loads(body)
    except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
        return None
    type_ = problem.get("type") if isinstance(problem, dict) else None
    return type_ if isinstance(type_, str) else None


def classify(status, body):
    """Category of one failed HTTP response, from its status and, when readable, its problem type.

    A readable problem type decides. Without one the status alone decides: 409 is a missing or
    stale index, 503 an unavailable runtime, anything else a failed request. The caller always
    gets one of these three, whatever the body holds.
    """
    type_ = _problem_type(body)
    if type_ is not None and type_.startswith(PROBLEM_TYPE):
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


def query(request, library, terms, supports, *, as_of=None, rule_case=None):
    """First verified reference that supports the question, in the engine's original order.

    ``request(path, data=None, text=False)`` must raise QueryError when a request fails.
    Page text is reused for one library and file name inside this call only. Authorization and
    evidence decisions are never reused: every reference is resolved again.
    """
    try:
        library = str(UUID(library))
    except (ValueError, AttributeError, TypeError):
        raise QueryError("request-failed") from None
    if as_of is not None or rule_case is not None:
        from membership import day

        day(as_of)
    root = f"/v1/libraries/{library}"
    response = request(root + "/search", {"query": terms})
    indices = usable_hits(response)
    if indices is None:
        raise QueryError("request-failed")
    hits = response["hits"]
    if not hits:
        return {"path": "empty", "reference": None}

    pages = {}

    def catalog():
        """The library's source catalog in one forward pass, or QueryError("request-failed").

        Each page is checked before it is used: an object with ``items`` and ``next_offset``; records
        with a non-empty ``id``, a positive integer ``version`` and a 64-digit lowercase ``sha256``;
        no repeated identifier, which would silently replace one record by another. ``next_offset``
        is either null or an integer strictly beyond the offset just read, and an empty page ends
        the catalog. A reply that breaks any of these is refused as a whole and nothing of it is
        kept, so the query always ends and never loops.
        """
        try:
            records, offset = {}, 0
            for _ in range(MAX_CATALOG_PAGES):
                page = request(root + f"/sources?limit=100&offset={offset}")
                if type(page) is not dict or "items" not in page or "next_offset" not in page:
                    raise ValueError("page")
                items, following = page["items"], page["next_offset"]
                if type(items) is not list:
                    raise ValueError("items")
                for item in items:
                    if (
                        type(item) is not dict
                        or type(item.get("id")) is not str
                        or not item["id"]
                        or type(item.get("version")) is not int
                        or item["version"] < 1
                        or type(item.get("sha256")) is not str
                        or not _SHA256.fullmatch(item["sha256"])
                    ):
                        raise ValueError("record")
                    if item["id"] in records:
                        raise ValueError("repeated identifier")
                    records[item["id"]] = item
                if following is None:
                    return records  # an empty catalog is a loaded catalog too
                if type(following) is not int or following <= offset or not items:
                    raise ValueError("next_offset")
                offset = following
            raise ValueError("too many pages")
        except QueryError:
            raise  # a request that failed keeps its own category
        except Exception:
            raise QueryError("request-failed") from None  # nothing of the reply is reported

    meta = _Catalog(catalog)

    def read(scope, name):
        if scope != library:
            raise QueryError("request-failed")
        # Page text is reused for this query only. A later query asks the service again, so the
        # service decides access each time; whether a reference is evidence is never reused.
        if name not in pages:
            pages[name] = request(root + "/wiki/" + name, text=True)
        return pages[name]

    verified = {}

    def identity(ref):
        return tuple(ref[k] for k in ("source_id", "version", "start_line", "end_line", "content_sha256"))

    def resolve(ref):
        fields = ("source_id", "version", "start_line", "end_line", "content_sha256")
        resolved = request(root + "/sources/resolve", {"source_ref": {k: ref[k] for k in fields}})

        if as_of is not None and isinstance(resolved, dict) and resolved.get("status") == "resolved":
            sid = ref["source_id"]
            if str(UUID(sid)) != sid:
                raise QueryError("request-failed")
            origin = request(root + f"/sources/{sid}/provenance")
            if (
                not isinstance(origin, dict)
                or origin.get("source_id") != sid
                or origin.get("sha256") != ref["content_sha256"]
                or not {"valid_from", "valid_until", "published_at"} <= origin.keys()
            ):
                return None
            # Publication, ingestion and the declared effective interval are distinct.
            resolved = dict(
                resolved,
                published=origin["published_at"],
                ingested=origin["ingested_at"][:10] if type(origin.get("ingested_at")) is str else None,
                valid_from=origin["valid_from"],
                valid_until=origin["valid_until"],
            )
        verified[identity(ref)] = resolved
        return resolved

    if rule_case is not None:
        # A rule and its exception may rank on different pages. Collect only
        # references, never concatenate snippets or treat ranking as authority.
        selected = [hits[index] for index in indices]
        grouped = {"source_refs": [r for hit in selected for r in hit.get("source_refs", [])]}
        pair = rule_pair(library, grouped, [], rule_case, as_of)
        path = "snippet"
        if pair is None:
            path = "page"
            filenames = dict.fromkeys(h["document"]["filename"] for h in selected)
            extra = [ref for name in filenames for ref in page_references(library, name, read, meta)]
            pair = rule_pair(library, grouped, extra, rule_case, as_of)
        if pair is None or not all(valid(ref) for ref in pair):
            return {"path": "insufficient", "reference": None}
        decision = decide(library, *pair, resolve, supports, as_of=as_of, condition=rule_case["condition"])
        ref = decision["reference"]
        if ref is None:
            return {"path": decision["status"], "reference": None}
        return {"path": path, "reference": ref, "text": verified[identity(ref)]["text"]}

    for index in indices:
        hit = hits[index]
        result = answer(library, hit, read, meta, resolve, supports, as_of=as_of, rule_case=rule_case)
        if result["reference"]:
            text = verified[identity(result["reference"])].get("text")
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
                body = b""  # a body that cannot be read is an unreadable one: the status decides
            try:
                failure.close()  # best effort: the reply is not needed any more
            except Exception:
                pass
            raise QueryError(classify(failure.code, body), failure.code) from None
        except (URLError, OSError, HTTPException, ValueError, RecursionError) as failure:
            # connection refused or timeout: the service did not answer; anything else is an
            # unusable reply. JSON that cannot be read, nesting too deep included, is a failed
            # request: not an unreachable service and never an empty result. Nothing is shown.
            unreachable = isinstance(failure, URLError) or not isinstance(
                failure, (HTTPException, ValueError, RecursionError)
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
