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
}


class Problem(Exception):
    def __init__(self, kind):
        self.kind = kind
        self.status, self.title = PROBLEMS[kind]
        super().__init__(self.title)

    def response(self):
        return JSONResponse(
            {
                "type": f"urn:lorelibrary:problem:{self.kind}",
                "title": self.title,
                "status": self.status,
            },
            status_code=self.status,
            media_type="application/problem+json",
        )
