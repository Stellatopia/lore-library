"""Run in a disposable unified library checkout with the real PostgreSQL/QMD fixtures."""

import asyncio
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from pipeline import cite
from psycopg.conninfo import conninfo_to_dict
from publication import Authority, Federation
from query import QueryError, fetch
from test_evidence_withdrawal import remove
from venue_lookup import Locator, compare_served


def test_served_venue(rigs, qmd_bin):
    dsn = os.environ["NETWORK_TEST_DSN"]
    opts = conninfo_to_dict(dsn)
    assert (opts["host"], opts["dbname"]) == ("127.0.0.1", "network_test")
    schema = "venue_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(f"CREATE SCHEMA {schema}")
        try:
            asyncio.run(scenario(rigs("venue", model=False, qmd=qmd_bin), dsn, schema))
        finally:
            db.execute(f"DROP SCHEMA {schema} CASCADE")


async def scenario(rig, dsn, schema):
    material = [
        ("Aurora", "Aurora 的场地编号是 Cedar。"),
        ("Cedar", "Cedar 所在园区是 Delta。"),
        ("Cedar", "Cedar 所在园区是 Wrong。"),
    ]
    records, metadata = {}, {}
    for name, line in material:
        lid = rig.library()["id"]
        raw = ("# Exhibit\n\n" + line + "\n").encode()
        meta = rig.upload(lid, "guide.md", raw)
        wiki = "# Guide\n\n" + name + " " + cite(meta, 3) + "\n"
        write = rig.c.put(
            rig.url(lid) + "/wiki/01-guide.md",
            content=wiki.encode(),
            headers={"content-type": "text/markdown", "if-match": '"0"'},
        )
        assert write.status_code == 200 and write.json()["index_current"]
        records[lid] = (name, Locator.from_source(meta, 3))
        metadata[lid] = meta
    a, b, c = records
    grants = {a, b, c}
    service = Federation(
        dsn,
        schema,
        "exhibits",
        lambda: Authority("admin", frozenset(grants), frozenset(records)),
        lambda: records,
        lambda _: 1,
    )
    service.initialize()
    for name in (a, b):
        service.approve(service.propose(name))
    request = fetch(urlsplit(str(rig.base_url)).port)
    question = "展览 Aurora 所在的园区是什么？"

    async def ask(reader=request, scope=None):
        return await compare_served(service, question, reader, scope)

    positive = await ask()
    assert positive["path"] == ["Aurora", "Cedar", "Delta"], positive
    assert positive["answer"] == "Delta" and c not in str(positive)
    assert [r["library_id"] for r in positive["sources"]] == [a, b]
    assert [r["source_id"] for r in positive["sources"]] == [metadata[k]["id"] for k in (a, b)]
    assert all(r["start_line"] == 3 for r in positive["sources"])
    assert positive["keyword_ranks"] == {a: [1], b: []}
    assert (await ask())["path"] == positive["path"]
    assert (await ask(scope=[]))["keyword_ranks"] == {}

    def mismatched(path, body):
        reply = request(path, body)
        if b in path and path.endswith("/resolve"):
            return dict(reply, content_sha256="0" * 64)
        return reply

    assert (await ask(mismatched))["answer"] is None
    reads = []

    def shift(path, body):
        result = request(path, body)
        if b in path and path.endswith("/resolve"):
            reads.append(path)
            if len(reads) == 2:
                service.remove(b)
                service.approve(service.propose(b))
        return result

    changed = await ask(shift)
    assert len(reads) == 2 and changed["answer"] is None and b not in str(changed)

    def outage(path, body):
        if b in path and path.endswith("/resolve"):
            raise QueryError("service-unreachable")
        return request(path, body)

    offline = await ask(outage)
    assert offline["status"] == "service-unreachable" and not offline["answer"]

    def revoke(path, body):
        result = request(path, body)
        if b in path and path.endswith("/resolve"):
            grants.discard(b)
        return result

    late = await ask(revoke)
    assert late["answer"] is None and b not in str(late)
    restricted = await ask()
    assert restricted["answer"] is None and restricted["keyword_ranks"] == {a: [1]}
    assert b not in str(restricted) and "Delta" not in str(restricted)
    grants.add(b)
    service.remove(b)
    removed = await ask()
    assert not removed["sources"] and b not in str(removed)
    service.approve(service.propose(b))
    remove(rig, b, metadata[b])
    withdrawn = await ask()
    assert not withdrawn["answer"] and not withdrawn["sources"]
    print(
        "VENUE "
        + json.dumps(
            dict(
                positive=positive,
                restricted=restricted,
                removed=removed,
                withdrawn=withdrawn,
                offline=offline,
            ),
            ensure_ascii=False,
        )
    )
