"""End-to-end checks for the synthetic PostgreSQL federation service."""

import asyncio
import os
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from publication import Authority, Federation
from test_graph_withdrawal import graph_for, libraries, libraries_of


@pytest.fixture()
def network():
    dsn = os.environ.get("NETWORK_TEST_DSN")
    if not dsn:
        pytest.skip("requires a disposable local network_test database")
    params = conninfo_to_dict(dsn)
    if params.get("host") != "127.0.0.1" or params.get("dbname") != "network_test":
        pytest.fail("expected a local network_test database")
    schema = "net_" + uuid4().hex
    live = libraries()
    rights = Authority("owner", frozenset(live), frozenset({"west", "east"}))
    revisions = dict.fromkeys(live, 1)
    principals = {
        "owner": rights,
        "admin": replace(rights, role="admin"),
        "limited": Authority("reader", frozenset(["west"]), frozenset()),
    }

    def session(who, name="n"):
        return Federation(dsn, schema, name, lambda: principals[who], lambda: live, revisions.get)

    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(f"CREATE SCHEMA {schema}")
        try:
            session("owner").initialize()
            yield session, live, principals, revisions
        finally:
            db.execute(f"DROP SCHEMA {schema} CASCADE")


def test_network_binding_and_scope(network):
    connect, live, _, revisions = network
    owner, limited = connect("owner"), connect("limited")
    other = connect("admin", "other")
    west, east = owner.propose("west"), owner.propose("east")
    with pytest.raises(PermissionError):
        owner.propose("north")
    with pytest.raises(PermissionError):
        other.approve(west)
    assert other.view().version == 0
    assert owner.approve(west) == 1
    assert owner.approve(west) == 1
    assert connect("admin").approve(east) == 2
    assert connect("owner").view().snapshot() == ("east", "west")
    assert limited.view().snapshot() == ("west",)
    assert limited.view(["east"]).snapshot() == ()
    assert owner.view([]).snapshot() == ()
    with pytest.raises(PermissionError):
        limited.remove("east")
    with pytest.raises(PermissionError):
        limited.approve(east)
    old = owner.view()
    assert old.version == 2
    assert owner.remove("east") == owner.remove("east") == 3
    assert not old.allows("east") and "east" in live
    with pytest.raises(PermissionError):
        owner.approve(east)
    assert owner.approve(owner.propose("east")) == 4
    assert not old.allows("east")
    revisions["west"] += 1
    assert owner.view().snapshot() == ("east",)
    with pytest.raises(PermissionError):
        owner.approve(west)
    assert owner.approve(owner.propose("west")) == 5


def test_revision_and_roles(network):
    connect, live, users, _ = network
    admin = connect("admin")
    before = admin.propose("west")
    label, doc = live["west"]
    live["west"] = label, replace(doc, text=doc.text + " changed")
    with pytest.raises(PermissionError):
        admin.approve(before)
    assert admin.approve(admin.propose("west")) == 1
    view = admin.view()
    assert view.allows("west")
    live["west"] = [live["west"], ("Delta", replace(doc, filename="second.md"))]
    assert not view.allows("west")
    assert admin.view().snapshot() == ()
    assert admin.approve(admin.propose("west")) == 2
    users["admin"] = users["limited"]
    with pytest.raises(PermissionError):
        admin.remove("west")
    del live["west"]
    assert not admin.view().allows("west")
    assert connect("owner").remove("west") == 3


def test_live_retrieval(network, tmp_path):
    connect, live, users, _ = network
    admin, limited = connect("admin"), connect("limited")
    for name in ["east", "west"]:
        admin.approve(admin.propose(name))

    async def scenario():
        graph, snapshot = await graph_for(str(tmp_path), "published", admin.view(), live)
        try:
            args = "Where does Aster drain?", graph, snapshot
            assert libraries_of(await admin.query(*args)) == ["west", "east"]
            result = await limited.query(*args)
            assert result["path"] == result["sources"] == []
            before = graph.get_knowledge_graph

            async def revoke(*a, **kw):
                answer = await before(*a, **kw)
                users["admin"] = users["limited"]
                return answer

            graph.get_knowledge_graph = revoke
            assert (await admin.query(*args))["sources"] == []
            connect("owner").remove("east")
            assert (await connect("owner").query(*args))["sources"] == []
        finally:
            await graph.finalize_storages()

    asyncio.run(scenario())


def test_concurrent_idempotence_and_expiry(network):
    from concurrent.futures import ThreadPoolExecutor

    connect, _, _, revisions = network
    owner = connect("owner")
    candidate = owner.propose("west")
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(owner.approve, [candidate] * 3)) == [1, 1, 1]
    assert owner.view().version == 1
    revisions.pop("west")
    assert owner.view().snapshot() == ()
    with pytest.raises(PermissionError):
        owner.approve(candidate)
