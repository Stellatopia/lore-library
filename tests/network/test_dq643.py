from unittest.mock import Mock

import pytest
from network.test_network_consistency_3 import NET, edge

from lore_library.network import bound_index, query
from lore_library.network.comparable_facts import compare_facts


@pytest.fixture
def ask(monkeypatch):
    rows = [edge("east", "founded-in", "2001"), edge("west", "founded-in", "2002")]
    for row in rows:
        row["properties"]["evidence"][0]["quote"] = f"甲机构成立于{row['target']}年"
    graph = dict(
        network_id=NET,
        build_id="b",
        generation=7,
        edges=rows,
        facts=compare_facts(NET, rows),
        incomplete=False,
        truncated=False,
    )
    read = Mock(return_value=graph)
    monkeypatch.setattr(bound_index, "read_bound_graph", read, raising=False)
    monkeypatch.setattr(query, "_render", lambda *args: "E1")
    monkeypatch.setattr(query.NetworkQueryService, "_prompt_current", lambda *args: True)
    service = query.NetworkQueryService(None, {}, None)
    model = Mock()
    model.complete.return_value.text = '{"status":"answered","answer":"确定为2001年[E1]"}'
    model.complete.return_value.usage = {}

    def run(question="甲机构成立年份", side=0):
        ref = rows[side]["properties"]["evidence"][0]
        draft = Mock(origin="raw", excerpt={**ref, "text": ref["quote"]})
        item = dict(file_sources=["lore-" + "a" * 32 + "-" + "b" * 64 + "-g7"])
        service.materials = Mock(
            return_value=dict(
                evidence=[("E", draft)],
                items=[item],
                rejected=[],
                status="ready",
                build_id="b",
                generation=7,
                single_library=False,
            )
        )
        return service.ask(NET, question, model=model, evidence_chars=10000)

    return run, graph, read


def test_question(ask):
    run, graph, read = ask
    assert run("甲机构地址")["grounding_status"] == "grounded"
    result = run()
    assert result["grounding_status"] == "insufficient_evidence"
    assert "确定为2001" not in result["answer"]
    assert [r["library_id"] for r in result["references"]] == ["east", "west"]
    assert all(r["path"] == "raw/a.md" and r["start_line"] == 1 for r in result["references"])
    assert "different founding years" in result["answer"]
    graph.update(edges=graph["edges"][1:], facts=[], incomplete=True)
    current = run(side=1)
    assert "2001" not in str(current) and "east" not in str(current)
    assert "2002" in current["answer"] and "未核全" in current["answer"]


def test_change(ask):
    run, graph, read = ask
    read.side_effect = [graph, {**graph, "generation": 8}]
    result = run()
    assert result["failure_reason"] == "index-paused"
    assert not result["references"] and not result["items"]
