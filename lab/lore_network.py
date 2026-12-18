"""Private network for explicitly approved venue facts. Originals stay in the library."""

import asyncio
import json
import re
from dataclasses import asdict
from uuid import UUID

import psycopg
from current_evidence import active, dated
from publication import Authority, Federation, Proposal
from venue_lookup import Locator, compare_served


def service(lib, records):
    dsn = json.loads((lib.opts.home.parent / "network.json").read_text())["dsn"]

    def revision(lid):
        if lid not in records or not active(lib.read, lid, records[lid][1].reference()):
            return 0
        data = lib.call(f"/v1/libraries/{lid}/wiki/lifecycle").json()
        # Changing the source collection also invalidates approval, even with no wiki edit.
        a, b = data["knowledge_revision"], data["corpus_revision"]
        return (a + b) * (a + b + 1) // 2 + b

    def authority():
        return Authority("owner", frozenset(records), frozenset(records))

    network = Federation(dsn, "venue", "exhibitions", authority, lambda: records, revision)
    with psycopg.connect(dsn, autocommit=True) as pg:
        pg.execute("CREATE SCHEMA IF NOT EXISTS venue")
        if not pg.execute("SELECT to_regclass('venue.networks')").fetchone()[0]:
            network.initialize()
    return network


def locate(lib, lid, sid, line):
    offset = 0
    while offset is not None:
        data = lib.read(f"/v1/libraries/{lid}/sources?offset={offset}")
        for meta in data["items"]:
            if meta["id"] == sid and meta.get("library_id") == lid:
                loc = Locator.from_source(meta, line)
                value = lib.resolve(lid, loc.reference())
                if value and re.fullmatch(
                    r"[A-Z][a-zA-Z0-9]+ (的场地编号是 [A-Z][a-zA-Z0-9]+|所在园区是 .+?)。", value
                ):
                    return loc, value
                raise ValueError("expected one verified exhibition or park relation")
        offset = data["next_offset"]
    raise ValueError("unknown source")


def network(lib, params):
    db = lib.db
    db.execute("CREATE TABLE IF NOT EXISTS publications(lid TEXT PRIMARY KEY, locator TEXT, proposal TEXT)")
    records = {}
    proposals = {}
    for lid, locator, proposal in db.execute("SELECT * FROM publications"):
        records[lid] = (lid, Locator(**json.loads(locator)))
        proposals[lid] = Proposal(**json.loads(proposal))
    s = service(lib, records)
    match params:
        case ["propose", name, sid, line]:
            lid = lib.library(name)
            loc, text = locate(lib, lid, str(UUID(sid)), int(line))
            records[lid] = (lid, loc)
            proposal = s.propose(lid)
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO publications VALUES (?,?,?)",
                    (lid, json.dumps(asdict(loc)), json.dumps(asdict(proposal))),
                )
            return asdict(proposal) | {"reference": loc.reference(), "text": text}
        case ["approve", name, digest]:
            lid = lib.library(name)
            p = proposals.get(lid)
            if not p or p.digest != digest:
                raise ValueError("missing or mismatched proposal")
            loc = records[lid][1]
            if not lib.resolve(lid, loc.reference()):
                raise ValueError("source no longer available")
            return {"revision": s.approve(p)}
        case ["remove", name]:
            lid = lib.library(name)
            version = s.remove(lid)
            with db:
                db.execute("DELETE FROM publications WHERE lid=?", (lid,))
            return {"revision": version}
        case ["show"]:
            view = s.view()
            return {"revision": view.version, "members": view.members}
        case ["ask", question, *names]:
            selection = [lib.library(name) for name in names] if names else None
            return asyncio.run(compare_served(s, question, dated(lib.read), selection))
        case _:
            raise ValueError(
                "network propose LIB SID LINE | approve LIB DIGEST "
                "| remove LIB | show | ask QUESTION [LIB ...]"
            )
