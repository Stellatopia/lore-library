"""Private PostgreSQL, temporary #524 originals and the fixed #525 model. No graph writes."""

from datetime import date
from shutil import copyfile

import pytest
from network.test_entity_decision import company, fixed
from network.test_entity_mentions import BODY, FIRST, FRUIT, wiki
from network.test_entity_mentions import build as build
from network.test_membership import network_db as network_db

from lore_library import network_migrate
from lore_library.library_disk import raw_file
from lore_library.network import entity_decisions_store
from lore_library.network.entity_decision import decide_mentions
from lore_library.network.entity_decisions_store import EntityDecisionStore
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError


def select(index, name):
    network = index.network.create_network(name)["id"]
    for key in ("east", "west"):
        index.network.select_library(network, key)
    hits, _ = index._prepare_mentions(network, "苹果")
    assert len(hits) == 4
    return network, hits


@pytest.fixture
def schema(network_db, tmp_path):
    # This branch lacks 0003-0011. Exercise the staged SQL only in the disposable database.
    plan = tmp_path / "plan"
    plan.mkdir()
    root = network_migrate.MIGRATIONS
    for path in root.glob("*.sql"):
        copyfile(path, plan / path.name)
    staged = root / "pending" / "0012_network_entity_decision.sql"
    copyfile(staged, plan / staged.name)
    network_db.migrate()
    assert network_migrate.apply(network_db.admin_dsn, plan) == [staged.stem]
    assert network_migrate.apply(network_db.admin_dsn, plan) == []


@pytest.fixture
def world(network_db, build, schema):
    index = NetworkIndexService(network_db.runtime_dsn, build.libraries, build.lightrag)
    return EntityDecisionStore(index), *select(index, "合成网")


def verdict(a, b, decision="same", source="user"):
    return {
        "decision": decision,
        "source": source,
        "left": {"mention": a, "alias": "甲"},
        "right": {"mention": b, "alias": "乙"},
    }


def scope(hit):
    return hit["library_id"], hit["source_id"], hit["version"]


def test_one_pending_then_user_wins_in_both_directions_on_rebuild(world, network_db):
    store, net, (a, b, c, _) = world
    index = store.index
    before = [lib.git.head() for lib in index.libraries.values()]
    pending = verdict(a, b, "pending", None)
    pending["left"]["alias"] = pending["right"]["alias"]
    assert not store.register(net, pending)["may_link"]
    renamed = store.register(net, verdict(b, a, "pending", None))
    assert not renamed["may_link"] and renamed["left"]["alias"] == "甲"
    assert len(store.affected(net, *scope(a))) == 1
    assert store.get(net, a, c) is None

    (auto,) = decide_mentions(index, net, [(a, b)], fixed())
    saved = store.register(net, auto)
    assert saved["decision"] == "different" and not saved["may_link"] and saved["source"] == "model"
    assert saved["left"]["alias"] == "苹果（水果）"
    user = store.register(net, verdict(b, a))
    assert user["may_link"] and user["source"] == "user"
    assert store.register(net, auto)["left"] == user["right"]
    assert store.register(net, pending)["decision"] == "same"
    assert before == [lib.git.head() for lib in index.libraries.values()]
    wiki(index.libraries["east"], {"k1": FIRST}, [FRUIT])
    before = [lib.git.head() for lib in index.libraries.values()]
    rebuilt = EntityDecisionStore(NetworkIndexService(index.conninfo, index.libraries, index.lightrag))
    (fresh_a, fresh_b, *_), _ = rebuilt.index._prepare_mentions(net, "苹果")
    assert rebuilt.get(net, fresh_b, fresh_a) == user
    assert rebuilt.get(net, fresh_a, fresh_b)["right"] == user["left"]
    assert before == [lib.git.head() for lib in index.libraries.values()]
    with network_db.admin_connect() as conn:
        ((left, right),) = conn.execute("SELECT left_ref, right_ref FROM network_entity_decision").fetchall()
        assert "context" not in left and "context" not in right


def test_withdrawing_a_user_same_returns_to_pending_and_blocks_the_model(world, network_db):
    store, net, (a, b, c, _) = world
    store.register(net, verdict(a, c))
    withdrawn = store.withdraw(net, a, c)
    assert withdrawn["decision"] == "pending" and withdrawn["source"] == "user"
    assert not withdrawn["may_link"] and withdrawn["left"]["mention"] == a
    # 模型重跑不得改回：重试入口与直接登记都被用户待确认挡住。
    (auto,) = decide_mentions(store.index, net, [(a, c)], fixed())
    assert store.register(net, auto)["decision"] == "pending"
    assert store.register(net, verdict(a, c))["may_link"]  # 用户之后仍可重新判定。
    assert store.withdraw(net, c, a)["decision"] == "pending"  # 方向无关。
    assert store.withdraw(net, a, b) is None  # 撤销从未判定过的配对无事发生。
    # 证据失效后撤销行不再沿用：读取拒判，来源退出仍按 #449 边界清理。
    with network_db.admin_connect() as conn:
        conn.execute("UPDATE network_source SET status='pending' WHERE library_id='west'")
    assert store.get(net, a, c) is None
    assert not store.affected(net, *scope(c))
    assert not store.affected(net, *scope(a))  # 撤销行不再沿用为有效依据。


def test_withdrawing_a_model_same_also_blocks_the_model_retry(network_db, build, schema):
    for key in ("east", "west"):
        path, data = raw_file("company.md", f"{key} 的苹果登记企号Q742".encode(), ingested=date(2026, 1, 1))
        build.libraries[key].apply({path: data}, "upload", "synthetic identifier")
    index = NetworkIndexService(network_db.runtime_dsn, build.libraries, build.lightrag)
    net = index.network.create_network("撤销模型同判")["id"]
    for key in ("east", "west"):
        index.network.select_library(net, key)
    hits, _ = index._prepare_mentions(net, "苹果")
    a, b = [hit for hit in hits if "企号" in hit["context"]]
    store = EntityDecisionStore(index)
    (auto,) = decide_mentions(index, net, [(a, b)], fixed(company))
    assert store.register(net, auto)["may_link"]
    withdrawn = store.withdraw(net, a, b)
    assert withdrawn["decision"] == "pending" and withdrawn["source"] == "user"
    (again,) = decide_mentions(index, net, [(a, b)], fixed(company))
    assert store.register(net, again)["decision"] == "pending"


def test_manual_split_blocks_even_a_verified_model_match(network_db, build, schema):
    for key in ("east", "west"):
        path, data = raw_file("company.md", f"{key} 的苹果登记企号Q742".encode(), ingested=date(2026, 1, 1))
        build.libraries[key].apply({path: data}, "upload", "synthetic identifier")
    index = NetworkIndexService(network_db.runtime_dsn, build.libraries, build.lightrag)
    net = index.network.create_network("公司")["id"]
    for key in ("east", "west"):
        index.network.select_library(net, key)
    hits, _ = index._prepare_mentions(net, "苹果")
    a, b = [hit for hit in hits if "企号" in hit["context"]]
    (auto,) = decide_mentions(index, net, [(a, b)], fixed(company))
    store = EntityDecisionStore(index)
    assert store.register(net, auto)["may_link"]
    split = verdict(a, b, "different")
    split["right"]["alias"] = split["left"]["alias"]
    manual = store.register(net, split)
    assert not manual["may_link"]
    assert store.register(net, auto) == manual
    assert store.get(net, b, a)["decision"] == "different"


def test_other_network_and_same_name_recreation_do_not_inherit(world, network_db):
    store, net, (a, b, c, d) = world
    other, (x, _, y, _) = select(store.index, "第二网")
    store.register(net, verdict(a, c))
    assert store.get(other, x, y) is None
    assert store.get(net, b, c) is None
    assert store.get(net, a, d) is None
    with pytest.raises(NetworkError, match="invalid-input"):
        store.register(net, verdict(a, y))
    separate = store.register(other, verdict(x, y, "different"))
    with network_db.admin_connect() as conn:
        conn.execute("DELETE FROM network WHERE id=%s", (net,))
        assert conn.execute("SELECT network_id::text FROM network_entity_decision").fetchall() == [(other,)]
    fresh, (new_a, _, new_c, _) = select(store.index, "合成网")
    assert fresh != net and store.get(fresh, new_a, new_c) is None
    assert store.get(other, x, y) == separate


def test_invalid_location_and_unsupported_model_claim_cannot_write(world, network_db):
    store, net, (a, b, *_) = world
    for invalid in (
        None,
        a,
        {"name": "苹果"},
        {**b, "column": 1},
        {**b, "context": "伪造"},
        {**b, "version": float(b["version"])},
        {**b, "path": "missing"},
    ):
        with pytest.raises(NetworkError, match="invalid-input"):
            store.register(net, verdict(a, invalid))
        assert store.get(net, a, invalid) is None
    for decision, source in [("same", "model"), ("pending", "user"), ("same", None), ("alias", "user")]:
        with pytest.raises(NetworkError, match="invalid-input"):
            store.register(net, verdict(a, b, decision, source))
    with pytest.raises(NetworkError, match="invalid-input"):
        store.register(net, {**verdict(a, b, "same", "model"), "anchor": "苹果"})
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT count(*) FROM network_entity_decision").fetchone() == (0,)


def test_both_endpoints_require_current_approval_and_unlink_cascades(world, network_db):
    store, net, (a, b, c, d) = world
    store.register(net, verdict(a, c))
    local = store.register(net, verdict(a, b, "different"))
    store.register(net, verdict(c, d, "different"))
    with network_db.admin_connect() as conn:
        conn.execute("UPDATE network_source SET status='pending' WHERE library_id='west'")
        assert store.get(net, a, c) is None
        assert store.affected(net, *scope(a)) == [local]
        assert not store.affected(net, *scope(c))
        with pytest.raises(NetworkError, match="invalid-input"):
            store.register(net, verdict(c, a))
        conn.execute("DELETE FROM network_library WHERE library_id='west'")
        assert conn.execute("SELECT count(*) FROM network_entity_decision").fetchone() == (1,)
    store.index.network.select_library(net, "west")
    assert store.get(net, a, c) is None
    assert store.get(net, a, b) == local


def test_expired_or_removed_original_refuses_still_approved_mapping(world):
    store, net, (a, b, c, _) = world
    local = store.register(net, verdict(a, b, "different"))
    store.register(net, verdict(a, c))
    lib = store.index.libraries["west"]
    path, data = raw_file(
        "notes.md", BODY.encode(), ingested=date(2026, 1, 1), lore={"lore_valid_until": "2000-01-01"}
    )
    _, changed = raw_file("notes.md", (BODY + "补充").encode(), ingested=date(2026, 1, 1))
    for body in (data, changed, None):
        lib.apply({path: body}, "update", "synthetic expiry or removal")
        assert store.get(net, a, c) is None
        with pytest.raises(NetworkError, match="invalid-input"):
            store.register(net, verdict(a, c))
        assert store.affected(net, *scope(a)) == [local]


def test_versioned_invalidation_is_local_even_if_bytes_and_locations_repeat(world, network_db, monkeypatch):
    store, net, (a, b, c, _) = world
    other, (x, _, y, _) = select(store.index, "第二网")
    store.register(net, verdict(a, c))
    local = store.register(net, verdict(a, b, "different"))
    other_local = store.register(other, verdict(x, y))
    lib = store.index.libraries["west"]
    path = c["path"]
    data = lib.read_bytes(path)
    lib.apply({path: None}, "update", "synthetic removal")
    latest, _ = lib.apply({path: data}, "upload", "synthetic re-add")
    assert store.get(net, a, c) is None
    assert not store.affected(net, *scope(c))
    with pytest.raises(NetworkError, match="invalid-input"):
        store.register(net, verdict(a, c))

    # Simulate #524 receiving the new addition revision instead of the first addition at this path.
    monkeypatch.setattr(lib, "source_versions", lambda: {path: latest})
    with network_db.admin_connect() as conn:
        conn.execute(
            "UPDATE network_source SET version=%s WHERE library_id='west' AND network_id=%s",
            (lib.source_versions()[path], net),
        )
    (_, _, fresh, _), _ = store.index._prepare_mentions(net, "苹果")
    assert fresh == {**c, "version": lib.source_versions()[path]} and fresh != c
    assert store.get(net, a, fresh) is None
    current = store.register(net, verdict(a, fresh, "different"))
    assert store.invalidate(net, *scope(c)) == 1
    assert store.invalidate(net, *scope(c)) == 0
    assert store.affected(net, *scope(fresh)) == [current]
    assert store.invalidate(net, *scope(a)) == 2
    assert not store.affected(net, *scope(a))
    assert not store.get(net, a, b) and local["decision"] == "different"
    with network_db.admin_connect() as conn:
        assert conn.execute("SELECT network_id::text FROM network_entity_decision").fetchall() == [(other,)]
    assert store.get(other, x, y) is None and other_local["may_link"]


@pytest.mark.parametrize("operation", ["get", "affected", "register"])
def test_two_valid_reads_at_disjoint_times_cannot_authorize_a_pair(world, network_db, monkeypatch, operation):
    store, net, (a, _, c, _) = world
    east, west = (store.index.libraries[key] for key in ("east", "west"))
    if operation != "register":
        assert store.register(net, verdict(a, c))["may_link"]
    path, expired = raw_file(
        "notes.md", BODY.encode(), ingested=date(2026, 1, 1), lore={"lore_status": "expired"}
    )
    original = west.read_bytes(path)
    west.apply({path: expired}, "update", "expire west")
    assert store.get(net, a, c) is None
    hits = entity_decisions_store._hits

    def switch_after_east(*args):
        result = hits(*args)
        if a in result:
            east.apply({path: expired}, "update", "expire east before restoring west")
            west.apply({path: original}, "update", "restore west")
        return result

    with monkeypatch.context() as patch, pytest.raises(NetworkError, match="version-changed"):
        patch.setattr(entity_decisions_store, "_hits", switch_after_east)
        if operation == "register":
            store.register(net, verdict(a, c))
        elif operation == "get":
            store.get(net, a, c)
        else:
            store.affected(net, *scope(a))
    assert store.get(net, a, c) is None
    with network_db.admin_connect() as conn:
        rows = conn.execute("SELECT decision, source FROM network_entity_decision").fetchall()
        assert rows == ([] if operation == "register" else [("same", "user")])
