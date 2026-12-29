"""Offline display against the fixed #636 comparison contract."""

from copy import deepcopy
from html import unescape

from network.test_network_consistency_3 import NET, OTHER, edge

from lore_library.network.comparable_facts import compare_facts
from lore_library.page.fact_display import fact_display


def test_founding_years_and_retraction():
    rows = [edge("east", "founded-in", "2001"), edge("west", "founded-in", "2002")]
    for row in rows:
        ref = row["properties"]["evidence"][0]
        ref["quote"] = f"甲机构成立于{row['target']}年"
    original = deepcopy(rows)
    pairs = compare_facts(NET, rows)
    detail = unescape(fact_display(rows, pairs))
    assert "甲机构" in detail and "founded-in" in detail and "2020" in detail
    assert "different founding years" in detail
    for library, year in [("east", "2001"), ("west", "2002")]:
        assert f"甲机构成立于{year}年" in detail
        assert f"/page/libraries/{library}/view?path=raw%2Fa.md&start=1&end=1" in detail

    answer = "甲机构确定成立于2001年"
    assert fact_display(rows, pairs, answer=answer) == fact_display(rows, pairs, answer="两份材料有分歧")
    assert answer not in fact_display(rows, pairs, answer=answer)
    assert "证据不足" in detail
    assert fact_display(rows, pairs, answer="无关回答", related=False) == "无关回答"

    current = rows[1:]
    refreshed = fact_display(current, compare_facts(NET, current), answer=answer)
    assert "2001" not in refreshed and "east" not in refreshed
    assert "甲机构成立于2002年" in refreshed and "/west/view?" in refreshed
    assert "different founding years" not in refreshed
    assert "2001" not in fact_display([], [], answer=answer)
    assert compare_facts(OTHER, rows) == []
    assert rows == original


def test_pending_reason_and_escaped_evidence():
    rows = [edge("east", "belongs-to", "甲局"), edge("west", "belongs-to", "乙局")]
    rows[0]["properties"]["evidence"][0]["quote"] = "<script>"
    result = fact_display(rows, compare_facts(NET, rows))
    assert "unresolved affiliation target" in result
    assert "&lt;script&gt;" in result and "<script>" not in result
    assert "证据不足" in result
