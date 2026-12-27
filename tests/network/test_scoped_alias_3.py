"""Exercise the decision store with real temporary originals and a fixed SQL boundary."""

from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import UUID

import pytest
from network.test_entity_decisions_store import schema as schema
from network.test_entity_decisions_store import select, verdict
from network.test_entity_decisions_store import world as world
from network.test_entity_mentions import NET, OTHER
from network.test_entity_mentions import build as build
from network.test_membership import network_db as network_db

from lore_library.network import entity_decisions_store as decisions
from lore_library.network.entity_decisions_store import EntityDecisionStore, pair_key, review_state
from lore_library.network.service import NetworkError


@pytest.fixture
def pair(build, monkeypatch):
    a = build._prepare_mentions(NET, "果园")[0][0]
    b = build._prepare_mentions(NET, "财报")[0][1]
    refs = decisions._pair(a, b)[1]
    rows = {UUID(net): (*refs, "same", "user", "甲", "乙", None, None, False, 0) for net in (NET, OTHER)}
    approved = {ref["library_id"] for ref in refs}
    conn = Mock()
    monkeypatch.setattr(decisions, "connect_database", lambda _: nullcontext(conn))
    build.network.list_libraries.side_effect = lambda net: [
        {"network_id": net, "library_id": key} for key in sorted(approved)
    ]

    def execute(sql, params=None):
        result = Mock()
        if "FROM pg_attribute" in sql:
            result.fetchone.return_value = (rows[UUID(NET)][-1] is not None,)
        elif "has_table_privilege" in sql:
            result.fetchone.return_value = (True,)
        elif "FROM public.network_source" in sql:
            net, library, source = params
            mapping = next(m for m in build.network.list_mappings.return_value if m["library_id"] == library)
            assert mapping["source_id"] == source
            result.fetchone.return_value = (
                (
                    str(net),
                    library,
                    source,
                    mapping["path"],
                    mapping["version"],
                    mapping["content_sha256"],
                    None,
                    "notes.md",
                    2,
                    0,
                    None,
                    "approved",
                    datetime(2026, 1, 1, tzinfo=UTC),
                    "1",
                )
                if library in approved
                else None
            )
        elif sql.startswith("INSERT"):
            net, key, left, right, x, y, first, second, decision, owner = params
            assert key.hex() == pair_key(a, b)
            old = rows[net]
            saved = old[-2] and decision == "same" and owner == "user"
            if old[-1] is not None:
                assert "alias_revision=d.alias_revision+1" in sql
            revision = old[-1] + 1 if old[-1] is not None else None
            rows[net] = (*old[:2], decision, owner, x, y, first, second, saved, revision)
        elif sql.startswith("UPDATE"):
            *values, net, key = params
            assert key.hex() == pair_key(a, b)
            left, right, decision, owner, x, y, first, second, saved, revision = rows[net]
            if "SET searchable=" in sql:
                (saved,) = values
            elif "SET left_alias=" in sql:
                x, y = values
            else:
                decision, owner, saved = values[0] if values else "pending", "user", False
                assert ("searchable=false" in sql) == (revision is not None)
            if revision is not None:
                assert "alias_revision=alias_revision+1" in sql
                revision += 1
            rows[net] = (left, right, decision, owner, x, y, first, second, saved, revision)
            result.rowcount = 1
        else:
            net = params[0]
            if net not in rows:
                result.fetchone.return_value = None
                return result
            row = rows[net]
            if "ANY" in sql:
                result.fetchall.return_value = [row] if approved == {"east", "west"} else []
            else:
                assert params[1].hex() == pair_key(a, b)
                result.fetchone.return_value = row if "SELECT left_ref" in sql else row[2:]
        return result

    conn.execute.side_effect = execute
    return EntityDecisionStore(build), a, b, rows, approved


def act(store, a, b, action, **kwargs):
    return store.act(NET, pair_key(a, b), action, expected=review_state(store.get(NET, a, b)), **kwargs)


def test_explicit_save_is_local_and_both_names_find_the_same_originals(pair):
    store, a, b, rows, _ = pair
    heads = [lib.git.head() for lib in store.index.libraries.values()]
    other = rows[UUID(OTHER)]
    assert store.lookup_alias(NET, a["name"]) == []
    saved = act(store, a, b, "save_alias")
    assert saved["searchable"]
    fresh = EntityDecisionStore(store.index)
    for name in (a["name"], b["name"]):
        assert fresh.lookup_alias(NET, name) == [saved]
        assert fresh.lookup_alias(OTHER, name) == []
    assert rows[UUID(OTHER)] == other
    assert heads == [lib.git.head() for lib in store.index.libraries.values()]
    assert fresh.lookup_alias(NET, "甲") == []
    renamed = act(store, a, b, "aliases", left_alias="新甲", right_alias="新乙")
    assert fresh.lookup_alias(NET, b["name"]) == [renamed]
    assert fresh.lookup_alias(NET, "新甲") == []


@pytest.mark.parametrize("action", ["withdraw", "different", "forget_alias"])
def test_revocation_stops_lookup_and_reconfirmation_needs_new_save(pair, action):
    store, a, b, _, _ = pair
    act(store, a, b, "save_alias")
    act(store, a, b, action)
    assert store.lookup_alias(NET, a["name"]) == []
    if action != "forget_alias":
        with pytest.raises(NetworkError):
            act(store, a, b, "save_alias")
        act(store, a, b, "same")
    assert store.lookup_alias(NET, b["name"]) == []


def test_display_rename_and_stale_state_do_not_save(pair):
    store, a, b, rows, _ = pair
    act(store, a, b, "different")
    stale = review_state(store.get(NET, a, b))
    renamed = act(store, a, b, "aliases", left_alias="同名", right_alias="同名")
    assert not renamed["may_link"]
    assert not store.lookup_alias(NET, "同名")
    before = rows.copy()
    with pytest.raises(NetworkError):
        store.act(NET, pair_key(a, b), "save_alias", expected=stale)
    assert rows == before


@pytest.mark.parametrize("change", ["unlink", "replace"])
def test_lost_side_disables_both_names(pair, change):
    store, a, b, rows, approved = pair
    saved = act(store, a, b, "save_alias")
    if change == "unlink":
        approved.remove("west")
    else:
        lib = store.index.libraries["west"]
        data = lib.read_bytes(b["path"])
        lib.apply({b["path"]: None}, "update", "remove")
        lib.apply({b["path"]: data}, "upload", "re-add")
    for name in (a["name"], b["name"]):
        assert store.lookup_alias(NET, name) == []
    before = rows.copy()
    with pytest.raises(NetworkError):
        store.act(NET, pair_key(a, b), "save_alias", expected=review_state(saved))
    assert rows == before


def test_incomplete_group_cannot_bridge_a_different_pair(pair, monkeypatch):
    store, a, b, _, _ = pair
    saved = act(store, a, b, "save_alias")
    c = store.index._prepare_mentions(NET, "苹果")[0][0]
    other = verdict(b, c)
    different = verdict(a, c, "different")
    pairs = [saved, {**other, "may_link": True, "searchable": True}, {**different, "may_link": False}]
    monkeypatch.setattr(store, "review", lambda *_: pairs)
    assert not store.lookup_alias(NET, a["name"])
    assert not store.lookup_alias(NET, b["name"])


def test_staged_store_reloads_and_clears_searchable_pair(world, network_db):
    store, net, (a, _, _, _) = world
    other, _ = select(store.index, "未选网")
    b = store.index._prepare_mentions(net, "财报")[0][1]
    row = store.register(net, verdict(a, b))
    key = pair_key(a, b)
    fresh = EntityDecisionStore(store.index)
    if row["alias_revision"] is None:
        assert fresh.get(net, a, b) == row
        assert not fresh.lookup_alias(net, a["name"])
        with pytest.raises(NetworkError, match="migration required"):
            fresh.act(net, key, "save_alias", expected=review_state(row))
        assert fresh.withdraw(net, b, a)["decision"] == "pending"
        return
    saved = store.act(net, key, "save_alias", expected=review_state(row))
    for name in (a["name"], b["name"]):
        assert fresh.lookup_alias(net, name) == [saved]
        assert fresh.lookup_alias(other, name) == []
    assert fresh.withdraw(net, b, a)["searchable"] is False
    fresh.register(net, verdict(a, b))
    assert fresh.lookup_alias(net, b["name"]) == []
    with network_db.admin_connect() as conn:
        assert conn.execute(
            "SELECT network_id::text, searchable FROM network_entity_decision"
        ).fetchall() == [(net, False)]


def test_save_requires_a_current_user_confirmation(pair):
    store, a, b, rows, _ = pair
    net = UUID(NET)
    row = rows[net]
    rows[net] = (*row[:3], "model", *row[4:])
    before = rows.copy()
    with pytest.raises(NetworkError):
        act(store, a, b, "save_alias")
    assert rows == before
    rows.pop(net)
    with pytest.raises(NetworkError):
        store.act(NET, pair_key(a, b), "save_alias", expected="unused")
    assert net not in rows


@pytest.mark.parametrize("action", ["withdraw", "different", "forget_alias"])
def test_replay(pair, action):
    store, a, b, rows, _ = pair
    old = review_state(store.get(NET, a, b))
    act(store, a, b, "save_alias")
    act(store, a, b, action)
    if action != "forget_alias":
        act(store, a, b, "same")
    before = rows.copy()
    with pytest.raises(NetworkError, match="version-changed"):
        store.act(NET, pair_key(a, b), "save_alias", expected=old)
    assert before == rows
    assert not store.lookup_alias(NET, a["name"])
    saved = act(store, a, b, "save_alias")
    assert store.lookup_alias(NET, b["name"]) == [saved]


def test_repeat(pair):
    store, a, b, _, _ = pair
    act(store, a, b, "save_alias")
    act(store, a, b, "same")
    assert store.lookup_alias(NET, a["name"])
    store.register(NET, verdict(b, a))
    assert store.lookup_alias(NET, b["name"])


def test_reverse(pair):
    store, a, b, _, _ = pair
    assert review_state(store.get(NET, a, b)) == review_state(store.get(NET, b, a))
    assert act(store, b, a, "save_alias")["searchable"]


def test_legacy_pair_keeps_verdict_and_display_without_alias_columns(pair):
    store, a, b, rows, _ = pair
    net = UUID(NET)
    rows[net] = (*rows[net][:-1], None)
    old = store.get(NET, a, b)
    assert old["may_link"] and old["left"]["alias"] == "甲"
    assert not store.lookup_alias(NET, a["name"])
    with pytest.raises(NetworkError, match="migration required"):
        act(store, a, b, "save_alias")
    assert store.get(NET, a, b) == old
    act(store, a, b, "aliases", left_alias="新甲", right_alias="新乙")
    assert store.register(NET, verdict(a, b))["may_link"]
    assert store.withdraw(NET, b, a)["decision"] == "pending"


def test_upgrade_preserves_existing_pair_and_requires_explicit_save(pair):
    store, a, b, rows, _ = pair
    net = UUID(NET)
    rows[net] = (*rows[net][:-1], None)
    old = store.get(NET, a, b)
    rows[net] = (*rows[net][:-1], 0)
    current = store.get(NET, a, b)
    assert current == {**old, "alias_revision": 0}
    assert not store.lookup_alias(NET, a["name"])
    with pytest.raises(NetworkError, match="version-changed"):
        store.act(NET, pair_key(a, b), "save_alias", expected=review_state(old))
    saved = act(store, b, a, "save_alias")
    for name in (a["name"], b["name"]):
        assert store.lookup_alias(NET, name) == [saved]
