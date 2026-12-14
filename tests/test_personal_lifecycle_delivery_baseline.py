"""B1 upgrade, concurrency and rebuild controls; disposable synthetic fixtures only."""

import hashlib
import shlex
import shutil
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_f18_sources import CommitIsLost
from test_personal_lifecycle_baseline import _canonical_manifest

from conftest import verified_cleanup_connection
from lore_library.app import create_app
from lore_library.migrate import MIGRATIONS, apply, expected_history


@pytest.fixture
def isolated_lifecycle(disposable, db, run_dsn):
    with verified_cleanup_connection(run_dsn, db):
        pass
    return disposable()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _insert_original(conn, library_id, source_id, version, data):
    conn.execute(
        "INSERT INTO public.raw_source "
        "(id,library_id,filename,format,version,byte_size,line_count,sha256) "
        "VALUES (%s,%s,'policy.md','md',%s,%s,1,%s)",
        (source_id, library_id, version, len(data), _digest(data)),
    )


@pytest.mark.admin
def test_forward_migration_preserves_legacy_and_enforces_scoped_identity(
    isolated_lifecycle, tmp_path, monkeypatch
):
    d = isolated_lifecycle
    legacy = tmp_path / "legacy-migrations"
    legacy.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql"))[:3]:
        shutil.copyfile(path, legacy / path.name)
    old_history = expected_history(legacy)
    assert len(old_history) == 3
    assert apply(d.admin_dsn, migrations_dir=legacy) == [v for v, _ in old_history]

    library, foreign, original, other = [uuid4() for _ in range(4)]
    data = b"original policy\n"
    wiki = "# Legacy\nOriginal note.\n"
    root = tmp_path / "originals"
    for lib, src in ((library, original), (foreign, other)):
        folder = root / str(lib)
        folder.mkdir(parents=True)
        (folder / str(src)).write_bytes(data)
    with d.runtime_connect() as conn:
        for lib in (library, foreign):
            conn.execute("INSERT INTO public.library (id,name) VALUES (%s,'Legacy')", (lib,))
        _insert_original(conn, library, original, 1, data)
        _insert_original(conn, foreign, other, 1, data)
        conn.execute(
            "INSERT INTO public.wiki_article "
            "(library_id,filename,title,content,sha256,citations,unverified) "
            "VALUES (%s,'01-note.md','Legacy',%s,%s,0,0)",
            (library, wiki, _digest(wiki.encode())),
        )
        old_row = conn.execute("SELECT * FROM public.raw_source WHERE id=%s", (original,)).fetchone()

    assert apply(d.admin_dsn) == ["0004_personal_lifecycle"]
    assert apply(d.admin_dsn) == []
    with d.admin_connect() as conn:
        history = conn.execute(
            "SELECT version,checksum FROM public.schema_migration ORDER BY version"
        ).fetchall()
        assert history[:3] == old_history
        assert len(history) == 4
    with d.runtime_connect() as conn:
        assert conn.execute("SELECT * FROM public.raw_source WHERE id=%s", (original,)).fetchone() == old_row
        assert conn.execute(
            "SELECT status,revision,predecessor_source_id FROM public.raw_source_lifecycle "
            "WHERE source_id=%s AND library_id=%s",
            (original, library),
        ).fetchone() == ("current", 1, None)
        for table, allowed in (
            ("raw_source", {"SELECT", "INSERT"}),
            ("raw_source_lifecycle", {"SELECT", "INSERT", "UPDATE"}),
            ("library_knowledge_state", {"SELECT", "INSERT", "UPDATE"}),
        ):
            held = {
                p
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                if conn.execute("SELECT has_table_privilege(%s,%s)", ("public." + table, p)).fetchone()[0]
            }
            assert held == allowed
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE public.raw_source SET version=2 WHERE id=%s", (original,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM public.raw_source_lifecycle WHERE source_id=%s", (original,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("TRUNCATE public.raw_source")

    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    monkeypatch.setenv("LORE_LIBRARY_SOURCE_ROOT", str(root))
    with TestClient(create_app(knowledge=False)) as client:
        base = f"/v1/libraries/{library}"
        state = client.get(base + "/wiki/lifecycle")
        assert state.status_code == 200, state.text
        assert state.headers["etag"] == '"1"'
        assert state.json() == {
            "knowledge_revision": 1,
            "corpus_revision": 1,
            "generation_corpus_revision": None,
            "freshness": "unknown",
            "manifest_sha256": _canonical_manifest([{"filename": "01-note.md", "content": wiki}]),
        }
        assert client.get(base + f"/sources/{original}/content").content == data

    # Illegal relationships are attempted only inside the run-owned disposable DB.
    with d.runtime_connect() as conn:
        first, second, wrong = [uuid4() for _ in range(3)]
        for src in (first, second, wrong):
            _insert_original(conn, library, src, 2, data)
        stmt = (
            "INSERT INTO public.raw_source_lifecycle (source_id,library_id,predecessor_source_id) "
            "VALUES (%s,%s,%s)"
        )
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(stmt, (wrong, library, other))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(stmt, (first, foreign, None))
        conn.execute(stmt, (first, library, original))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(stmt, (second, library, original))


def test_concurrent_replacement_commits_exactly_one_successor(rigs):
    rig = rigs("lc-concurrent-source", model=False)
    library = rig.library()["id"]
    original = rig.upload(library, "policy.md", b"v1\n")
    base = rig.url(library)
    target = base + f"/sources/{original['id']}"
    lifecycle = rig.c.get(target + "/lifecycle")
    assert lifecycle.status_code == 200, lifecycle.text
    tag = lifecycle.headers["etag"]
    before = rig.c.get(base + "/wiki/lifecycle").json()
    barrier = Barrier(2, timeout=10)

    def replace(data):
        barrier.wait()
        return rig.c.post(
            target + "/versions",
            params={"filename": "policy.md"},
            content=data,
            headers={"content-type": "application/octet-stream", "if-match": tag},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(replace, (b"v2-left\n", b"v2-right\n")))
    assert sorted(r.status_code for r in responses) == [201, 412]
    winner = next(r.json() for r in responses if r.status_code == 201)
    assert winner["version"] == 2 and winner["id"] != original["id"]
    assert rig.c.get(target + "/content").content == b"v1\n"
    assert rig.c.get(base + "/sources").json()["items"] == [winner]
    after = rig.c.get(base + "/wiki/lifecycle").json()
    assert after["corpus_revision"] == before["corpus_revision"] + 1
    assert after["knowledge_revision"] == before["knowledge_revision"]
    assert len(list((rig.root / library).iterdir())) == 2


class KnownRollback(CommitIsLost):
    def commit(self):
        self.commits += 1
        self._conn.rollback()
        raise psycopg.errors.CheckViolation("synthetic known rejection")


@pytest.mark.admin
@pytest.mark.parametrize("fault", ["known", "unknown_rollback", "unknown_commit"])
def test_replacement_fault_keeps_old_bytes_and_never_replays(
    isolated_lifecycle, tmp_path, monkeypatch, fault
):
    d = isolated_lifecycle
    apply(d.admin_dsn)
    root = tmp_path / "source-root"
    root.mkdir()
    monkeypatch.setenv("LORE_LIBRARY_DATABASE_URL", d.runtime_dsn)
    monkeypatch.setenv("LORE_LIBRARY_SOURCE_ROOT", str(root))
    armed, wrappers = False, []

    def connect():
        conn = psycopg.connect(d.runtime_dsn)
        if armed:
            wrapper = (
                KnownRollback(conn)
                if fault == "known"
                else CommitIsLost(conn, committed=fault == "unknown_commit")
            )
            wrappers.append(wrapper)
            return wrapper
        return conn

    with TestClient(create_app(connect=connect, knowledge=False)) as client:
        library = client.post("/v1/libraries", json={"name": "fault"}).json()["id"]
        base = f"/v1/libraries/{library}"
        original = client.post(
            base + "/sources",
            params={"filename": "policy.md"},
            content=b"v1\n",
            headers={"content-type": "application/octet-stream"},
        )
        assert original.status_code == 201
        target = base + f"/sources/{original.json()['id']}"
        lc = client.get(target + "/lifecycle")
        assert lc.status_code == 200, lc.text
        before = client.get(base + "/wiki/lifecycle").json()
        armed = True
        try:
            result = client.post(
                target + "/versions",
                params={"filename": "policy.md"},
                content=b"v2\n",
                headers={"content-type": "application/octet-stream", "if-match": lc.headers["etag"]},
            )
        finally:
            armed = False
        assert sum(w.commits for w in wrappers) == 1
        if fault == "known":
            assert result.status_code == 500
        else:
            assert result.status_code == 503
            assert result.json()["type"] == "urn:lorelibrary:problem:commit-outcome-unknown"
        committed = fault == "unknown_commit"
        active = client.get(base + "/sources").json()["items"]
        assert len(active) == 1
        assert active[0]["version"] == (2 if committed else 1)
        assert client.get(target + "/content").content == b"v1\n"
        after = client.get(base + "/wiki/lifecycle").json()
        assert after["corpus_revision"] == before["corpus_revision"] + int(committed)
    with d.runtime_connect() as conn:
        assert conn.execute("SELECT count(*) FROM public.raw_source").fetchone()[0] == 1 + int(committed)
    assert sorted(p.read_bytes() for p in (root / library).iterdir()) == (
        [b"v1\n"] if fault == "known" else [b"v1\n", b"v2\n"]
    )


@pytest.mark.usefixtures("fresh")
def test_noop_never_invokes_native_update_and_failed_rebuild_recovers(rigs, qmd_bin, tmp_path):
    updates = tmp_path / "updates"
    fault = tmp_path / "fail-update"
    wrapper = tmp_path / "qmd-wrapper"
    wrapper.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "update" ]; then\n'
        f"  echo update >> {shlex.quote(str(updates))}\n"
        f"  if [ -f {shlex.quote(str(fault))} ]; then\n"
        "    echo PRIVATE-REBUILD-DETAIL >&2; exit 2\n"
        "  fi\n"
        "fi\n"
        f'exec {shlex.quote(qmd_bin)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    rig = rigs("lc-rebuild", model=False, qmd=str(wrapper))
    base = rig.url(rig.library()["id"])
    path = base + "/wiki/01-note.md"

    def put(content, revision):
        return rig.c.put(
            path,
            content=content.encode(),
            headers={"content-type": "text/markdown", "if-match": f'"{revision}"'},
        )

    first = "# Note\nold-term\n"
    changed = "# Note\nnew-term\n"
    start = put(first, 0)
    assert start.status_code == 200, start.text
    assert start.json()["index_current"] is True
    count = len(updates.read_text().splitlines())
    assert count == 1
    fault.touch()
    same = put(first, 1)
    assert same.status_code == 200
    assert same.json()["state"]["knowledge_revision"] == 1
    assert same.json()["index_current"] is True
    assert len(updates.read_text().splitlines()) == count
    failed = put(changed, 1)
    assert failed.status_code == 200, failed.text
    assert failed.json()["state"]["knowledge_revision"] == 2
    assert failed.json()["index_current"] is False
    assert failed.json()["index_error"] == "index-build-failed"
    assert "PRIVATE-REBUILD-DETAIL" not in failed.text
    assert rig.c.get(path).text == changed
    assert rig.c.get(base + "/index").json()["current"] is False
    assert len(updates.read_text().splitlines()) == count + 1
    fault.unlink()
    recovered = rig.c.post(base + "/index")
    assert recovered.status_code == 200
    assert recovered.json()["current"] is True
    assert rig.c.get(base + "/wiki/lifecycle").json()["knowledge_revision"] == 2
    assert len(updates.read_text().splitlines()) == count + 2
    assert not rig.marker.exists()
