"""#638. Fixed names and approvals, real temporary originals, no engine or database."""

import json
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from datetime import date
from unittest.mock import Mock

import pytest
from network.test_entity_decision import fixed
from network.test_entity_mentions import NET, OTHER, wiki

from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.network.entity_candidates import network_candidates
from lore_library.network.entity_decision import decide_mentions
from lore_library.network.entity_graph import _key, _project
from lore_library.network.rebuild import NetworkIndexService

NAMES = ("北京研究院", "北京研究所")
EAST = "🌌北京研究院，机构代码：BJ-37。"
WEST = "北京研究所，机构代码：BJ-37。"


@pytest.fixture
def index(tmp_path):
    with ExitStack() as stack:
        libraries = {
            key: stack.enter_context(DiskLibrary.create(tmp_path / key, name=key))
            for key in ("east", "west", "third")
        }
        service = NetworkIndexService(None, libraries, Mock())
        service.network = Mock()
        service.network.list_libraries.return_value = [
            {"network_id": net, "library_id": key}
            for net, keys in ((NET, libraries), (OTHER, ("east", "third")))
            for key in keys
        ]
        service.network.list_mappings.return_value = []
        yield service
        assert not service.lightrag.mock_calls


def upload(index, key, text, *, status="approved"):
    library = index.libraries[key]
    path, data = raw_file("notes.md", f"登记\n{text}\n".encode(), ingested=date(2026, 1, 1))
    library.apply({path: data}, "upload", "synthetic registration")
    (source,) = library.sources()
    mapping = {
        "network_id": NET,
        "library_id": key,
        "status": status,
        "path": path,
        "source_id": source["source_id"],
        "version": library.source_versions()[path],
        "content_sha256": source["content_sha256"],
    }
    index.network.list_mappings.return_value.append(mapping)
    return mapping


def snapshot(index):
    return {
        key: (lib.git.head(), [(r["path"], lib.read_bytes(r["path"])) for r in lib.sources()])
        for key, lib in index.libraries.items()
    }, deepcopy(index.network.list_mappings.return_value)


def prepare(index, net=NET, *, names=NAMES):
    hits, relations = [], []
    for name in names:
        found, rows = index._prepare_mentions(net, name)
        hits.extend(found)
        relations.extend(rows)
    return hits, relations


def same_reply(request):
    # Propose the same anchor even on the negative controls. #525 checks both originals.
    data = json.loads(request.prompt)
    return {
        "mentions": {
            ref: {"quote": hit["context"], "meaning": "登记机构", "label": "机构"}
            for ref, hit in data["mentions"].items()
        },
        "pairs": [{"left": a, "right": b, "decision": "same", "anchor": "BJ-37"} for a, b in data["pairs"]],
    }


def test_raw_candidates_are_scoped_and_rechecked_before_projection(index):
    upload(index, "east", EAST)
    west = upload(index, "west", WEST)
    third = upload(index, "third", WEST, status="pending")
    index.network.list_mappings.return_value.append({**third, "network_id": OTHER, "status": "approved"})
    before = snapshot(index)
    hits, rows = prepare(index)
    assert not rows
    assert [(m["library_id"], m["context"]) for m in hits] == [("east", EAST), ("west", WEST)]
    foreign, _ = prepare(index, OTHER)
    assert [m["library_id"] for m in foreign] == ["third"]
    result = network_candidates(NET, hits + foreign)
    assert not result.truncated and not result.pairs
    ((left, right),) = result.ambiguous
    assert (left, right) == tuple(hits)
    assert [(m["line"], m["column"], m["end_column"]) for m in hits] == [(2, 2, 7), (2, 1, 6)]
    (candidate,) = result.evidence
    assert candidate.reasons == ("identifier:bj-37",)
    assert network_candidates(OTHER, hits + foreign).ambiguous == ()
    assert network_candidates(NET, hits, changed=set()).ambiguous == ()
    changed = candidate.right[0].source
    assert network_candidates(NET, hits, changed={changed}).ambiguous == ((right, left),)
    assert not network_candidates(
        NET, hits, changed={replace(changed, version=changed.version + 1)}
    ).ambiguous

    model = fixed(same_reply)
    (decision,) = decide_mentions(index, NET, result.pairs, model, ambiguous=result.ambiguous)
    assert (decision["decision"], decision["anchor"]) == ("same", "BJ-37")
    keyed = {_key(hit): hit for hit in hits}
    admissions = {(m["library_id"], m["source_id"]): "approved" for m in hits}
    assert len(_project(keyed, [], [], admissions)[0]) == 2
    nodes, edges = _project(keyed, [], [{**decision, "may_link": True}], admissions)
    assert len(nodes) == 1 and not edges
    assert [m["mention"] for m in nodes[0]["properties"]["mentions"]] == hits
    assert snapshot(index) == before

    west["status"] = "pending"
    after = snapshot(index)
    live, _ = prepare(index)
    assert live == [left] and not network_candidates(NET, live).ambiguous
    assert decide_mentions(index, NET, result.pairs, model, ambiguous=result.ambiguous) == []
    model.complete.assert_called_once()
    assert snapshot(index) == after


@pytest.mark.parametrize(
    "name, reason, same_name",
    [
        ("北京天文研究所", "near_name:北京天文", False),
        ("北京天文研究院", "name:北京天文研究院", True),
    ],
)
def test_near_or_same_name_with_different_codes_stays_pending(index, name, reason, same_name):
    east = EAST.replace("北京", "北京天文")
    text = f"{name}，机构代码：BJ-38。"
    upload(index, "east", east)
    upload(index, "west", text)
    for key, quote in (("east", east), ("west", text)):
        wiki(
            index.libraries[key],
            {"k1": quote},
            [
                {
                    "subject": quote.split("，")[0].lstrip("🌌"),
                    "subject_type": "organization",
                    "verb": "registered-as",
                    "object": quote.split("：")[1].rstrip("。"),
                    "object_type": "code",
                    "evidence": "k1",
                }
            ],
        )
    before = snapshot(index)
    hits, rows = prepare(index, names=("北京天文研究院", name))
    # A relation alone cannot bring back a withdrawn position.
    assert not network_candidates(NET, hits[:1], relations=rows).evidence
    result = network_candidates(NET, hits, relations=rows)
    assert len(result.pairs) == int(same_name) and len(result.ambiguous) == int(not same_name)
    (candidate,) = result.evidence
    assert candidate.reasons == (reason,)
    for side in (candidate.left, candidate.right):
        raw, endpoint = side
        assert raw.line == endpoint.line == 2 and raw.column == endpoint.column
        assert (endpoint.entity_type, endpoint.role, endpoint.citation) == ("organization", "subject", "k1")
    (decision,) = decide_mentions(index, NET, result.pairs, fixed(same_reply), ambiguous=result.ambiguous)
    assert (decision["decision"], decision["source"], decision["anchor"]) == ("pending", None, "")
    assert [decision[side]["quote"] for side in ("left", "right")] == [east, text]
    keyed = {_key(hit): hit for hit in hits}
    admissions = {(m["library_id"], m["source_id"]): "approved" for m in hits}
    nodes, _ = _project(keyed, [], [{**decision, "may_link": False}], admissions)
    assert len(nodes) == 2
    assert snapshot(index) == before


def test_short_stem_with_different_codes_has_no_shared_clue(index):
    upload(index, "east", EAST)
    upload(index, "west", WEST.replace("BJ-37", "BJ-38"))
    hits, _ = prepare(index)
    assert len(hits) == 2
    result = network_candidates(NET, hits)
    assert not result.evidence and not result.truncated


def test_distinct_positions_are_not_collapsed_or_paired_within_one_library(index):
    upload(index, "east", f"{EAST}{EAST}")
    upload(index, "west", WEST)
    hits, _ = prepare(index)
    result = network_candidates(NET, hits + hits)
    assert not result.pairs and not result.truncated
    assert [(a["column"], b["library_id"]) for a, b in result.ambiguous] == [
        (2, "west"),
        (2 + len(EAST), "west"),
    ]
    limited = network_candidates(NET, hits, limit=1)
    assert limited.truncated and limited.ambiguous == result.ambiguous[:1]
    with pytest.raises(ValueError):
        network_candidates(NET, hits, limit=9)


def test_mixed_names_keep_reasons_in_graph_argument_order(index):
    upload(index, "east", EAST)
    upload(index, "west", f"{WEST}{EAST}")
    hits, _ = prepare(index)
    result = network_candidates(NET, hits)
    assert [m["name"] for m in result.pairs[0]] == [NAMES[0], NAMES[0]]
    assert [m["name"] for m in result.ambiguous[0]] == list(NAMES)
    assert [item.reasons for item in result.evidence] == [("name:北京研究院",), ("identifier:bj-37",)]
    assert network_candidates(NET, reversed(hits)) == result
