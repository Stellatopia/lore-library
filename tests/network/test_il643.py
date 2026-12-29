"""Cross-check the current projection against standalone HTML without a service."""

from copy import deepcopy
from html import unescape
from urllib.parse import quote

import pytest
from network import test_entity_mentions as mentions
from network.test_network_consistency_4 import publish, read

from lore_library.page.fact_display import fact_display

pytest_plugins = ("network.test_network_consistency_4",)
QUOTES = {"east": "苹果成立于2001年", "west": "苹果成立于2002年"}


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setattr(mentions, "BODY", "合成记录\n苹果成立于2001年，苹果成立于2002年。\n")
    yield from mentions.build.__wrapped__(tmp_path)


def test_founding_display(build, projection):
    store, rows, _ = projection
    for key, lib in build.libraries.items():
        sentence = QUOTES[key]
        relation = {
            "subject": "苹果",
            "subject_type": "organization",
            "verb": "founded-in",
            "object": sentence[-5:-1],
            "object_type": "year",
            "qualifier.period": "2020",
            "evidence": "k1",
        }
        mentions.wiki(lib, {"k1": sentence}, [relation])
    graph, _ = publish(build, store, rows)
    heads = [lib.git.head() for lib in build.libraries.values()]
    result = read(build, graph, store)
    before = deepcopy(result)
    draft = "苹果确定成立于2001年"
    html = fact_display(result["edges"], result["facts"], answer=draft)
    assert result == before
    assert html == fact_display(result["edges"], result["facts"])
    assert "可能冲突" in html and "证据不足" in html and "different founding years" in html
    assert html.count("2020") == 2
    links = {}
    for mapping in build.network.list_mappings.return_value:
        key = mapping["library_id"]
        path = quote(mapping["path"], safe="")
        links[key] = f'<a href="/page/libraries/{key}/view?path={path}&start=2&end=2">{QUOTES[key]}</a>'
        assert links[key] in unescape(html)
    build.network.list_mappings.return_value[0]["status"] = "revoked"
    current = read(build, graph, store)
    assert not current["facts"]
    rendered = fact_display(current["edges"], current["facts"], answer=draft)
    assert unescape(rendered) == f"<p>当前证据</p><ul><li>2020 {links['west']}</li></ul>"
    assert heads == [lib.git.head() for lib in build.libraries.values()]
