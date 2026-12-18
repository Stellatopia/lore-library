"""Synchronize two genuine HTTP transactions at the library mutation lock."""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import pytest
from test_intake import AGENT, OTHER, TEXT, digest, listed, upload


@pytest.mark.usefixtures("fresh")
def test_same_library_retries_have_one_identity(rigs, db):
    rig = rigs("ll62-race")
    lid = rig.library()["id"]

    def submit(name):
        return upload(rig, lid, name, TEXT, **AGENT, Digest=digest(TEXT))

    with ThreadPoolExecutor(max_workers=2) as pool:
        with db.transaction():
            db.execute("SELECT id FROM public.library WHERE id = %s FOR UPDATE", (lid,))
            requests = [pool.submit(submit, n) for n in ("a.md", "b.md")]
            end = monotonic() + 5
            while True:
                waiting = db.execute(
                    "SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted AND pid IN "
                    "(SELECT pid FROM pg_stat_activity WHERE datname=current_database() "
                    "AND usename=current_user)"
                ).fetchone()[0]
                if waiting >= 2:
                    break
                if monotonic() >= end:
                    pytest.fail("two concurrent writers did not reach the lock")
                sleep(0.02)
        responses = [f.result(timeout=8) for f in requests]
    assert [r.status_code for r in responses] == [201, 201]
    assert len({r.json()["id"] for r in responses}) == 1
    assert len(listed(rig, lid)) == 1
    assert upload(rig, lid, "a.md", OTHER, **AGENT, Digest=digest(OTHER)).status_code == 201
    assert len(listed(rig, lid)) == 2
    peer = rig.library()["id"]
    assert (
        upload(rig, peer, "a.md", TEXT, **AGENT, Digest=digest(TEXT)).json()["id"]
        != responses[0].json()["id"]
    )
