from hashlib import sha256
from html import unescape
from types import SimpleNamespace as NS
from unittest.mock import Mock
from urllib.parse import parse_qsl, urlsplit

import pytest
from network.test_network_consistency_3 import NET, edge

from lore_library.network import bound_index
from lore_library.network.comparable_facts import compare_facts
from lore_library.page import routes, views


def test_details(monkeypatch):
    service = Mock()
    service.get_network.return_value = dict(id=NET, name="网")
    service.list_libraries.return_value = []
    service.list_pending.return_value = []
    service.list_mappings.return_value = []
    index = Mock()
    build = dict(
        build_id="b",
        generation=7,
        status="succeeded",
        documents_total=2,
        documents_succeeded=2,
        documents_failed=0,
    )
    index.status.return_value = dict(state="ready", latest_build=build, generation=7)
    store = Mock()
    store.review.return_value = None
    monkeypatch.setattr(routes, "EntityDecisionStore", lambda _: store)
    edges = [edge("east", "founded-in", "2001"), edge("west", "founded-in", "2002")]
    for row in edges:
        row["properties"]["evidence"][0]["content_sha256"] = sha256(b"body").hexdigest()
    result = dict(
        network_id=NET,
        build_id="b",
        generation=7,
        edges=edges,
        facts=compare_facts(NET, edges),
        incomplete=False,
        truncated=False,
    )
    read = Mock(return_value=result)
    monkeypatch.setattr(bound_index, "read_bound_graph", read, raising=False)

    def page():
        data = routes.network_page_data(
            NS(service=service, index=index), NS(libraries=lambda _: ([], [])), NET
        )
        return unescape(views.network_page(**data))

    detail = page()
    detail_before = detail
    read.assert_called_once_with(index, NET, "b", 7, store)
    assert "different founding years" in detail
    for side in ("east", "west"):
        assert f"/{side}/view?path=raw%2Fa.md&start=1&end=1" in detail
    query = dict(parse_qsl(urlsplit(detail.split("/west/view")[1].split('"')[0]).query))
    request = NS(query_params=query, app=NS(state=NS(network=NS(index=index))))
    snapshot = NS(paths=["raw/a.md"])
    source = NS(status="current", body="body")
    monkeypatch.setattr(routes, "raw_source_of", lambda *_: source)
    args = (request, snapshot, "west", "raw/a.md", "1", "1")
    routes._verify_location(*args)
    source.body = "changed"
    with pytest.raises(routes.Problem):
        routes._verify_location(*args)
    read.reset_mock()
    result.update(edges=edges[1:], facts=[], incomplete=True)
    detail = page()
    assert "2001" not in detail and "east" not in detail and "2002" in detail
    assert "未能核全" in detail
    result.update(generation=8)
    assert "2002" not in page()
    index.status.return_value["state"] = "paused"
    assert "2002" not in page()
    assert read.call_count == 2

    index.status.return_value["state"] = "ready"
    source.body = "苹果成立于2002年"
    west = dict(
        edges[1]["properties"]["evidence"][0],
        quote=source.body,
        content_sha256=sha256(source.body.encode()).hexdigest(),
    )
    del west["network_id"]
    result.update(generation=7, edges=[], locations=[west])
    refreshed = page()
    assert source.body in refreshed and "未能核全" in refreshed
    assert all(text not in refreshed for text in ("east", "2001", "founded-in", "different founding years"))
    request.query_params = dict(parse_qsl(urlsplit(refreshed.split("/west/view")[1].split('"')[0]).query))
    routes._verify_location(*args)
    for field in ("digest", "version", "generation", "build", "source_id", "quote"):
        original = request.query_params[field]
        request.query_params[field] = "wrong"
        with pytest.raises(routes.Problem):
            routes._verify_location(*args)
        request.query_params[field] = original
    with pytest.raises(routes.Problem):
        routes._verify_location(*args[:-1], "2")
    request.query_params = dict(parse_qsl(urlsplit(detail_before.split("/east/view")[1].split('"')[0]).query))
    with pytest.raises(routes.Problem):
        routes._verify_location(request, snapshot, "east", "raw/a.md", "1", "1")
    result["locations"] = []
    assert "2002" not in page()
