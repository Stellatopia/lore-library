"""The check immediately before a whole Wiki publication. No publisher or index service."""

from contextlib import contextmanager
from datetime import date
from hashlib import sha256
from unittest.mock import patch

import psycopg
import pytest
from test_admission import (
    CompileScript,
    attach_network,
    compile_plan,
    compile_write,
    created_library,
    uploaded,
)
from test_admission import files as files
from test_admission import network_db as network_db
from test_wiki_votes import proposal as proposal

from files.test_wiki_candidates import DATA, PATHS, RAW, RELATIONS, article, baseline
from lore_library.files_index import marks_of
from lore_library.library_disk import raw_file
from lore_library.network.service import NetworkError
from lore_library.wiki_candidates import WikiCandidates


def approve(proposal):
    service, store, a, b, key, change = proposal
    service.approve_wiki(a, key, change, runtime_dir=store.runtime_dir)
    last = service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir)
    assert last["ready"]
    return last["selected_at"]


@contextmanager
def checked(proposal, members):
    service, store, _, _, key, change = proposal
    library = store.library

    def state():
        files = {
            path: path.read_bytes()
            for root in (library.path / "wiki", library.path / "lore", store.runtime_dir / "wiki-candidates")
            for path in root.rglob("*")
            if path.is_file()
        }
        return library.git.head(), marks_of(library.git, "wiki"), files, store.pending()

    before = state()
    try:
        guard = service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=store.runtime_dir)
        with patch.object(library, "apply", side_effect=AssertionError("unexpected write")), guard as batch:
            assert batch == before[-1] and len(batch["items"]) == 8
            yield batch
    finally:
        assert state() == before


def test_precondition_accepts_actual_compile_then_detects_an_unsynced_edit(files, network_db):
    network_db.migrate()
    service = attach_network(files, network_db)
    key = created_library(files, "personal")["id"]
    path = uploaded(files, key, "first.md", b"# First\n\nalpha1 appears here.\n")["path"]
    a, b = [service.create_network(name)["id"] for name in ("alpha", "beta")]
    for net in (a, b):
        service.select_library(net, key)
    files.app.state.model = CompileScript(
        {"plan": compile_plan([path]), "write:first-note": compile_write([path])}
    )
    library = service.libraries.get(key)
    store = WikiCandidates(files.app.state.runtime_dir, library)
    report = files.post(f"/v1/libraries/{key}/wiki/generate", json={}).json()
    change = report["change_id"]
    assert change and not report["published"]
    members = approve((service, store, a, b, key, change))
    head = library.git.head()
    with service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=store.runtime_dir) as batch:
        assert batch == store.pending(change) and len(batch["items"]) == 1
    original = library.path / path
    original.write_bytes(original.read_bytes().replace(b"# First", b"# Other"))
    with pytest.raises(NetworkError, match="version-changed"):
        with service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=store.runtime_dir):
            pytest.fail("the working copy changed after approval")
    assert library.git.head() == head and not library.articles()


def test_precondition_all_eight_or_none_on_repeat_after_membership_changes(proposal):
    service, store, _, b, key, change = proposal
    members = approve(proposal)
    with checked(proposal, members) as batch:
        assert [item["path"] for item in batch["items"]] == PATHS
    assert service.remove_library(b, key)["removed"]
    with pytest.raises(NetworkError, match="version-changed"), checked(proposal, members):
        pytest.fail("a departed member changed the scope of this release")
    service.select_library(b, key)
    current = service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)
    assert current["waiting"] == [b]
    with pytest.raises(NetworkError, match="wiki-votes-pending"), checked(proposal, current["selected_at"]):
        pytest.fail("the old vote cannot cover re-selection")
    assert service.approve_wiki(b, key, change, runtime_dir=store.runtime_dir)["ready"]
    with checked(proposal, current["selected_at"]):
        assert not store.library.articles()


def test_precondition_old_version_missing_vote_and_rejection_are_distinct(proposal):
    service, store, a, b, key, _ = proposal
    members = approve(proposal)
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[-1]] = article("New proposal")
    new = store.register(changes, baseline(store.library))["change_id"]
    with pytest.raises(NetworkError, match="version-changed"), checked(proposal, members):
        pytest.fail("the old version is no longer current")
    revised = service, store, a, b, key, new
    service.approve_wiki(a, key, new, runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError, match="wiki-votes-pending"), checked(revised, members):
        pytest.fail("the other network only approved the previous version")
    service.reject_wiki(b, key, new, "wrong orbit", runtime_dir=store.runtime_dir)
    with pytest.raises(NetworkError, match="wiki-rejected"), checked(revised, members):
        pytest.fail("rejected batch")


@pytest.mark.parametrize("changed", ["create", "update", "remove", "missing", "readd", "revoked"])
def test_precondition_one_conflict_blocks_mixed_batch(proposal, changed):
    service, store, a, b, key, _ = proposal
    library = store.library
    update, remove, create = PATHS[:3]
    library.apply({update: article("Old"), remove: article("Drop"), RELATIONS: b"[]\n"}, "compile", "old")
    changes = dict.fromkeys(PATHS, article())
    changes[remove] = None
    change = store.register(changes, baseline(library))["change_id"]
    mixed = service, store, a, b, key, change
    members = approve(mixed)
    with checked(mixed, members) as batch:
        assert [i["action"] for i in batch["items"]] == ["update", "remove", *(["create"] * 6)]
    if changed == "revoked":
        source = batch["sources"][RAW]
        service.reject(a, key, source["source_id"], source["version"], "withdrawn")
    elif changed == "readd":
        library.apply({RAW: None}, "update", "delete")
        library.apply({RAW: DATA}, "upload", "same bytes")
    elif changed == "missing":
        library.apply({remove: None}, "update", "removed elsewhere")
    else:
        path = {"create": create, "update": update, "remove": remove}[changed]
        library.apply({path: article("Concurrent")}, "compile", "conflict")
    assert service.wiki_vote_progress(key, change, runtime_dir=store.runtime_dir)["status"] == "approved"
    with pytest.raises(NetworkError, match="version-changed"), checked(mixed, members):
        pytest.fail("no subset can pass")
    assert library.read_bytes(RELATIONS) == b"[]\n"


@pytest.mark.parametrize("change", ["expired", "edited", "deleted"])
def test_precondition_only_eighth_article_depends_on_changed_original(proposal, monkeypatch, change):
    service, store, a, b, key, _ = proposal
    library = store.library
    extra, data = raw_file(
        "other.md",
        b"Jade orbits Amber. Background.\n",
        ingested="2026-01-02",
        lore={"lore_valid_until": "2026-12-31"},
    )
    library.apply({extra: data}, "upload", "independent evidence")
    for network in (a, b):
        (mapping,) = service.refresh(network, key)
        service.approve(network, key, mapping["source_id"], mapping["version"])
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[-1]] = article().replace(RAW.encode(), extra.encode())
    base = {**baseline(library), extra: sha256(data).hexdigest()}
    mixed = service, store, a, b, key, store.register(changes, base)["change_id"]
    members = approve(mixed)
    monkeypatch.setattr("lore_library.network.service.today", lambda: date(2026, 12, 31))
    with checked(mixed, members) as batch:
        assert set(batch["sources"]) == {RAW, extra}
    if change == "expired":
        monkeypatch.setattr("lore_library.network.service.today", lambda: date(2027, 1, 1))
    else:
        library.apply({extra: data + b"More.\n" if change == "edited" else None}, "update", change)
    with pytest.raises(NetworkError, match="version-changed"), checked(mixed, members):
        pytest.fail("the other seven articles are not a release")


@pytest.mark.parametrize(
    "target, replacement",
    [(b"Jade orbits Amber.", b"Wrong quote."), (b'evidence: "k1"', b'evidence: "k9"')],
)
def test_precondition_reverifies_each_citation_and_relation(proposal, target, replacement):
    service, store, a, b, key, _ = proposal
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[-1]] = article().replace(target, replacement)
    assert changes[PATHS[-1]] != article()
    version = store.register(changes, baseline(store.library))["change_id"]
    invalid = service, store, a, b, key, version
    members = approve(invalid)
    with pytest.raises(NetworkError, match="version-changed"), checked(invalid, members):
        pytest.fail("a matching source digest alone cannot verify a citation")


def test_precondition_missing_store_stays_absent(proposal):
    service, store, _, _, key, change = proposal
    members = approve(proposal)
    missing = store.runtime_dir / "absent"
    with pytest.raises(NetworkError, match="version-changed"):
        with service.wiki_publish_guard(key, change, selected_at=members, runtime_dir=missing):
            pytest.fail("missing candidate")
    assert not missing.exists()


def test_precondition_membership_stays_locked_through_caller_and_releases_on_error(proposal, network_db):
    members = approve(proposal)
    key = proposal[4]
    with network_db.admin_connect() as other:
        lock = "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 472))"
        with pytest.raises(RuntimeError, match="abort"), checked(proposal, members):
            assert not other.execute(lock, (key,)).fetchone()[0]
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute("SELECT 1 FROM network_library WHERE library_id=%s FOR UPDATE NOWAIT", (key,))
            raise RuntimeError("abort")
        assert other.execute(lock, (key,)).fetchone()[0]
        assert (
            other.execute(
                "SELECT 1 FROM network_library WHERE library_id=%s FOR UPDATE NOWAIT", (key,)
            ).rowcount
            == 2
        )
