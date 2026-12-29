"""What a route answers when the library modules refuse, and the problems that are new here.

The reasons a route meets come from ``lore_library/library_disk.py``, ``library_git.py`` and
``library_hub.py``. The reason names the kind of the problem; one test holds every reason the
modules raise up to the table in ``lore_library/files_api.py``.
"""

import json
import re
from pathlib import Path

import pytest

import lore_library
from lore_library.files_api import KINDS, OUTCOME_UNKNOWN, problem_for
from lore_library.library_git import LibraryError
from lore_library.problems import PROBLEMS, Problem

NEW = {"invalid-source-file": 422, "duplicate-library-name": 409, "storage-failure": 503}

# The reason of a ``LibraryError``, the kind it is answered as, and the status of that kind.
ANSWERED = [
    ("commit-outcome-unknown", "commit-outcome-unknown", 503),
    ("invalid-library", "invalid-input", 422),
    ("not-a-library", "storage-failure", 503),
    ("library-unavailable", "storage-failure", 503),
    ("library-not-found", "library-not-found", 404),
    ("library-archived", "library-archived", 409),
    ("library-exists", "duplicate-library-name", 409),
    ("stale-revision", "stale-revision", 412),
    ("invalid-source-file", "invalid-source-file", 422),
    ("source-not-found", "source-not-found", 404),
    ("hub-unavailable", "storage-failure", 503),
    ("hub-misconfigured", "storage-failure", 503),
    ("library-inside-repository", "storage-failure", 503),
    ("library-closed", "storage-failure", 503),
]
# Reasons the modules raise that have no kind of their own: a read, a write or Git that went
# wrong, or a library that is not what it should be. ``invalid-source-file`` and
# ``source-not-found`` have kinds of their own now: a listed source that cannot be read is 422,
# one no file is known by is 404.
STORAGE_FAILURES = frozenset(
    {
        "article-not-found",
        "dirty-tree",
        "git-failed",
        "git-unavailable",
        "invalid-article-file",
        "invalid-revision",
        "io-failure",
        "library-closed",
        "library-not-created",
        "nested-repository",
        "not-a-directory",
        "not-a-library-repository",
        "not-a-regular-file",
        "path-missing",
        "recovery-failed",
        "symbolic-link",
    }
)
MODULES = ("library_disk.py", "library_git.py", "library_hub.py")


def body(problem):
    return json.loads(problem.response().body)


def raised():
    """Every reason the library modules raise, read from their source."""
    reasons = set()
    for name in MODULES:
        source = (Path(lore_library.__file__).parent / name).read_text(encoding="utf-8")
        reasons |= set(re.findall(r'LibraryError\(\s*"([a-z-]+)"', source))
    return reasons


@pytest.mark.parametrize(("kind", "status"), NEW.items(), ids=list(NEW))
def test_a_new_kind_answers_with_its_status(kind, status):
    response = Problem(kind).response()
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    assert json.loads(response.body) == {
        "type": f"urn:lorelibrary:problem:{kind}",  # spelled as the table of the errors names it
        "title": PROBLEMS[kind][1],
        "status": status,
    }


def test_a_problem_with_a_detail_carries_it():
    problem = Problem("library-not-found", detail="library-not-found: nobody")
    assert body(problem) == {
        "type": "urn:lorelibrary:problem:library-not-found",
        "title": "Library not found",
        "status": 404,
        "detail": "library-not-found: nobody",
    }
    assert problem.response().headers.get("connection") is None
    assert Problem("storage-failure", detail="x", close=True).response().headers["connection"] == "close"


def test_a_problem_without_a_detail_is_what_it_was():
    problem = Problem("invalid-input")
    assert set(body(problem)) == {"type", "title", "status"}
    assert body(problem)["type"] == "urn:lorelibrary:problem:invalid-input"


@pytest.mark.parametrize(("reason", "kind", "status"), ANSWERED, ids=[row[0] for row in ANSWERED])
def test_each_listed_reason_is_answered_by_its_kind(reason, kind, status):
    problem = problem_for(LibraryError(reason, "what the module says"))
    assert problem.kind == kind and problem.status == status
    expected = OUTCOME_UNKNOWN if reason == "commit-outcome-unknown" else f"{reason}: what the module says"
    assert body(problem)["detail"] == expected  # the reason, and what the module says of it


@pytest.mark.parametrize("reason", ["recovery-failed", "dirty-tree", "a-reason-nobody-registered"])
def test_any_other_reason_is_a_failure_of_the_storage(reason):
    problem = problem_for(LibraryError(reason, "what the module says"))
    assert problem.kind == "storage-failure" and problem.status == 503
    assert body(problem)["detail"] == f"{reason}: what the module says"  # the reason is not lost


def test_every_reason_the_modules_raise_is_accounted_for():
    unknown = raised() - set(KINDS) - STORAGE_FAILURES
    assert not unknown, (
        f"give each a kind in files_api.KINDS, or list it in STORAGE_FAILURES: {sorted(unknown)}"
    )
    assert not (set(KINDS) | STORAGE_FAILURES) - raised(), "a reason is listed that no module raises"


def test_the_callers_error_reference_lists_every_4xx_problem():
    """Every 4xx problem in ``PROBLEMS`` has a row in ``docs/technical/error-codes.md``."""
    reference = Path(__file__).resolve().parents[2] / "docs" / "technical" / "error-codes.md"
    text = reference.read_text(encoding="utf-8")
    four_xx = {kind for kind, (status, _) in PROBLEMS.items() if 400 <= status < 500}
    assert four_xx, "the table has no 4xx problems to document"
    missing = sorted(kind for kind in four_xx if f"`{kind}`" not in text)
    assert not missing, f"document these 4xx problems in {reference}: {missing}"
