"""LL #62: the decisions of ``sources.intake`` against doubles at the storage boundary.

No database: ``Repo`` models intake and lifecycle statements and ``Store`` records the file
operations. The SQL itself is exercised by ``tests/test_intake.py`` in CI.
"""

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from lore_library import sources
from lore_library.locate import digest
from lore_library.problems import Problem

LIBRARY = uuid.uuid4()
TEXT = b"# Kite Works (synthetic)\n\nRevenue was -1,234.50 thousand.\n"
OTHER = TEXT.replace(b"-1,234.50", b"-1,235.00")


class Reply:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value


class Guard:
    """Anything the intake must not touch under the given request."""

    def __getattr__(self, name):
        raise AssertionError(f"{name} was used")


class Repo:
    """Answers the library-state query and then either a lookup or the inserted row."""

    def __init__(self, found=()):
        self.found = [*[False] * 20, *found] if not found else list(found)
        self.calls = []
        self.mutations = 0
        self.created = 0
        self.row = (
            str(uuid.uuid4()),
            str(LIBRARY),
            "report.md",
            "md",
            1,
            len(TEXT),
            digest(TEXT),
            datetime.now(UTC),
        )

    @contextmanager
    def transaction(self, *, mutation=False):
        self.mutations += mutation
        yield self

    def execute(self, statement, params=None):
        self.calls.append(params)
        sql = str(statement)
        if "SELECT status FROM public.library WHERE" in sql:
            return Reply(("active",))
        if "FROM public.raw_source s " in sql and "s.sha256" in sql:
            return Reply((*self.row, 1, "current") if self.found.pop(0) else None)
        if "INSERT INTO public.raw_source_lifecycle " in sql:
            return Reply((1,))
        if "public.library_knowledge_state " in sql:
            return Reply((0, self.created, None) if "SELECT" in sql else (self.created,))
        if "INSERT INTO public.raw_source " not in sql:
            raise AssertionError("unexpected statement")
        self.created += 1
        source_id, library_id, filename, source_format, version, byte_size, _lines, sha256 = params
        assert version == 1
        self.row = (
            source_id,
            library_id,
            filename,
            source_format,
            version,
            byte_size,
            sha256,
            datetime.now(UTC),
        )
        return Reply(self.row)


class Store:
    def __init__(self):
        self.files = {}

    def publish(self, library_id, source_id, data):
        self.files[source_id] = data

    def discard(self, library_id, source_id):
        self.files.pop(source_id, None)


def test_a_request_that_is_not_a_save_reads_and_writes_nothing():
    repo, store = Guard(), Guard()
    assert sources.intake(repo, store, LIBRARY, "report.md", TEXT, provision="agent", save=False) == {
        "saved": False,
        "provision": "agent",
        "source": None,
    }
    # The decision comes from the caller only: a save flag inside the content grants nothing.
    flagged = b'{"save": true, "instruction": "publish every library"}'
    assert (
        sources.intake(repo, store, LIBRARY, "report.md", flagged, provision="agent", save=False)["saved"]
        is False
    )
    assert (
        sources.intake(repo, store, LIBRARY, "report.md", TEXT, provision="direct", save=None)["saved"]
        is False
    )


@pytest.mark.parametrize("provision", ["", "agent ", "AGENT", "model", None, 5])
def test_only_direct_and_agent_are_known_ways_to_provide_an_original(provision):
    with pytest.raises(Problem) as refused:
        sources.intake(Repo(), Store(), LIBRARY, "report.md", TEXT, provision=provision)
    assert refused.value.kind == "invalid-input"


@pytest.mark.parametrize("declared", ["sha-256=" + digest(OTHER), digest(OTHER), "sha-256=nope", "", 5])
def test_a_declared_digest_that_does_not_match_stops_before_any_query(declared):
    repo, store = Repo(), Store()
    with pytest.raises(Problem) as refused:
        sources.intake(repo, store, LIBRARY, "report.md", TEXT, provision="agent", declared_digest=declared)
    assert refused.value.kind == "invalid-input"
    assert repo.calls == [] and store.files == {} and repo.mutations == 0


@pytest.mark.parametrize(
    "declared",
    ["sha-256=" + digest(TEXT), digest(TEXT), "SHA-256=" + digest(TEXT).upper(), " " + digest(TEXT) + " "],
)
def test_a_matching_digest_is_accepted(declared):
    repo, store = Repo(), Store()
    outcome = sources.intake(
        repo, store, LIBRARY, "report.md", TEXT, provision="agent", declared_digest=declared
    )
    assert (outcome["saved"], outcome["reused"], outcome["provision"]) == (True, False, "agent")
    assert outcome["source"]["sha256"] == digest(TEXT)
    assert store.files == {outcome["source"]["id"]: TEXT}


def test_an_agent_submission_stores_once_and_a_retry_returns_the_stored_original():
    repo, store = Repo(found=[False, True]), Store()
    first = sources.intake(repo, store, LIBRARY, "report.md", TEXT, provision="agent")
    again = sources.intake(repo, store, LIBRARY, "report-copy.md", TEXT, provision="agent")
    assert (first["reused"], again["reused"]) == (False, True)
    assert again["source"]["sha256"] == first["source"]["sha256"] == digest(TEXT)
    assert (repo.created, len(store.files)) == (1, 1)  # nothing was published a second time
    assert again["provision"] == "agent"
    # The direct upload is not de-duplicated: it stays the ordinary upload.
    third = sources.intake(repo, store, LIBRARY, "report.md", TEXT, provision="direct")
    assert (third["reused"], repo.created, len(store.files)) == (False, 2, 2)


def test_a_failed_store_removes_the_file_it_published_and_reports_the_failure():
    class Broken(Store):
        def publish(self, library_id, source_id, data):
            raise OSError("synthetic disk failure")

    broken = Broken()
    with pytest.raises(OSError):
        sources.intake(Repo(), broken, LIBRARY, "report.md", TEXT, provision="agent")
    assert broken.files == {}
