"""Stable public problems; internal dependency errors are never returned."""

from fastapi.responses import JSONResponse

PROBLEMS = {
    "malformed-json": (400, "Malformed JSON"),
    "invalid-input": (422, "Invalid input"),
    "library-not-found": (404, "Library not found"),
    "network-not-found": (404, "Network not found"),
    "library-archived": (409, "Archived library metadata conflict"),
    "stale-revision": (412, "Stale precondition"),
    "missing-precondition": (428, "Missing precondition"),
    "internal-error": (500, "Unexpected internal failure"),
    "persistence-unavailable": (503, "Persistence unavailable"),
    "commit-outcome-unknown": (503, "Commit outcome unknown"),
    "source-not-found": (404, "Source not found"),
    "source-too-large": (413, "Source too large"),
    "unsupported-media-type": (415, "Unsupported media type"),
    "upload-timeout": (408, "Upload timeout"),
    "source-integrity-failure": (500, "Source integrity failure"),
    "wiki-not-found": (404, "Wiki article not found"),
    "run-not-found": (404, "Run not found"),
    "index-missing": (409, "Index missing"),
    "runtime-unavailable": (503, "Runtime unavailable"),
    "runtime-busy": (503, "Runtime busy"),
    "invalid-source-file": (422, "Invalid source file"),
    "duplicate-library-name": (409, "Duplicate library name"),
    "storage-failure": (503, "Storage failure"),
    "invalid-wiki-state": (409, "Invalid Wiki batch state"),
    "invalid-source-state": (409, "Invalid source state"),
    "remove-blocked": (409, "Remove blocked"),
    "library-referenced": (409, "Library still referenced by a knowledge network"),
    "default-upload-library": (409, "Default upload library of a knowledge network"),
    "revision-not-found": (404, "Revision not found"),
    "path-not-found": (404, "Path not found"),
}


class Problem(Exception):
    def __init__(self, kind, *, detail=None, close=False):
        """``close``: the connection ends with this response, so an unread request body is not drained.

        ``detail``: an explanation for the caller, in the body when given; absent otherwise.
        """
        self.kind = kind
        self.close = close
        self.detail = detail
        self.status, self.title = PROBLEMS[kind]
        super().__init__(self.title)

    def response(self):
        headers = {"Connection": "close"} if self.close else None
        body = {
            "type": f"urn:lorelibrary:problem:{self.kind}",
            "title": self.title,
            "status": self.status,
        }
        if self.detail is not None:
            body["detail"] = self.detail
        return JSONResponse(
            body,
            status_code=self.status,
            media_type="application/problem+json",
            headers=headers,
        )
