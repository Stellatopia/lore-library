"""Stable public problems; internal dependency errors are never returned."""

from fastapi.responses import JSONResponse

PROBLEMS = {
    "malformed-json": (400, "Malformed JSON"),
    "invalid-input": (422, "Invalid input"),
    "library-not-found": (404, "Library not found"),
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
    "index-missing": (409, "Index missing"),
    "runtime-unavailable": (503, "Runtime unavailable"),
    "runtime-busy": (503, "Runtime busy"),
}


class Problem(Exception):
    def __init__(self, kind, *, close=False):
        """``close``: the connection ends with this response, so an unread request body is not drained."""
        self.kind = kind
        self.close = close
        self.operation_id = None  # set only for an admitted Generate/Ask, together with the status
        self.evidence_status = None
        self.status, self.title = PROBLEMS[kind]
        super().__init__(self.title)

    def response(self):
        headers = {"Connection": "close"} if self.close else None
        return JSONResponse(
            {
                "type": f"urn:lorelibrary:problem:{self.kind}",
                "title": self.title,
                "status": self.status,
            }
            | (
                {"operation_id": self.operation_id, "evidence_status": self.evidence_status}
                if self.operation_id
                else {}
            ),
            status_code=self.status,
            media_type="application/problem+json",
            headers=headers,
        )
