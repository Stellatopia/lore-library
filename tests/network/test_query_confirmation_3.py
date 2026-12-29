"""#648. Fixed retrieval and storage inputs, real mention preparation and decision reads."""

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID

import pytest
from psycopg.errors import InsufficientPrivilege, UndefinedTable

from lore_library.network import entity_decisions_store as store
from lore_library.network.query import NetworkQueryService
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError

NET = str(UUID(int=1))
OTHER = str(UUID(int=2))
QUESTION = "星河院的项目与远山社的金额能否归给同一家机构？"


@pytest.fixture
def case(monkeypatch):
    data = dict(chunks=[], entities=[])
    sources = {}
    build = dict(network_id=NET, generation=7, build_id="current", selected=set(), documents={}, mappings={})
    state = SimpleNamespace(row=None, reads=[], hits=[], sources=sources, build=build, data=data)

    def add(lib, text):
        name = text[:3]
        path = "raw/a.md"
        mapping = dict(
            network_id=NET,
            library_id=lib,
            source_id=lib,
            path=path,
            version=2,
            content_sha256=lib * 64,
            title=name,
            status="approved",
            recorded_at="first",
        )
        build["mappings"][lib, lib] = mapping
        build["selected"].add(lib)
        document = dict(library_id=lib, kind="raw", file_source=lib)
        build["documents"][lib] = document
        sources[lib] = SimpleNamespace(
            **{**mapping, "status": "current"},
            mapping=mapping,
            library_name=lib,
            library_title=lib,
            library=lib,
            document=document,
            fields={},
            kind="raw",
            record=dict(line_offset=0),
            body="前文：" + text + "后文。",
        )
        data["chunks"].append(dict(file_path=lib, content=text))
        data["entities"].append(dict(file_path=lib, entity_name=name))

    state.add = add
    add("a", "星河院编号A7，项目为星桥。")
    add("b", "远山社编号A7，金额十万。")

    class Library:
        def revision(self):
            return 2

    class Connection:
        def execute(self, sql, params):
            assert sql.startswith("SELECT") and "network_entity_decision" in sql
            state.reads.append(params)
            if isinstance(state.row, Exception):
                raise state.row
            # Under 0012 the searchable flag and alias revision are absent.
            row = (*state.row, False, None) if state.row is not None else None
            return SimpleNamespace(fetchone=lambda: row)

    def approved(index, conn, snapshot, ref):
        lib = ref["library_id"]
        snapshot.admissions[lib, ref["source_id"]] = sources[lib].mapping["recorded_at"]
        return Library(), sources[lib].mapping, 2

    def collect(index, library, lib, mappings, items, skipped, *, as_of):
        source = sources[lib]
        items.append(SimpleNamespace(kind="raw", path=source.path, text=source.body))
        return {source.path: mappings[0]}, {}, {}

    original = store.EntityDecisionStore.get

    def get(self, network, left, right):
        state.hits.append((left, right))
        return original(self, network, left, right)

    monkeypatch.setattr(store, "connect_database", lambda _: nullcontext(Connection()))
    monkeypatch.setattr(store, "_approved_source", approved)
    monkeypatch.setattr(store.EntityDecisionStore, "get", get)
    monkeypatch.setattr(NetworkIndexService, "_collect_library", collect)
    service = NetworkQueryService(
        None, {}, SimpleNamespace(query_data=lambda *a, **k: {"data": data}), model=object(), max_hops=4
    )
    monkeypatch.setattr(service, "_build", lambda network: build)
    monkeypatch.setattr(service, "_library_info", lambda lib, cache: (Library(), None, None))
    monkeypatch.setattr(service, "_verified_document", lambda path, build, cache: sources[path])
    state.service = service
    return state


@pytest.mark.parametrize("depth", [0, 3])
@pytest.mark.parametrize("whole", [True, False])
def test_current_absence_returns_one_question_before_answer(case, depth, whole):
    chunk = case.data["chunks"][0]
    if whole:
        case.sources["a"].body = "前文：" + chunk["content"]
        chunk["content"] = case.sources["a"].body
    else:
        case.sources["a"].body += "未入选。"
    materials = case.service.materials(NET, QUESTION, max_hops=depth)
    result = case.service.ask(NET, QUESTION, max_hops=depth)
    assert result["model_calls"] == 0 and result["grounding_status"] == "pending_confirmation"
    assert len(case.hits) == 2
    for response in (materials, result):
        confirmation = response["confirmation"]
        assert confirmation["status"] == "pending" and confirmation["pair_ref"]
        assert confirmation["max_hops"] == depth and confirmation["generation"] == 7
        assert confirmation["reasons"] == ["identifier:a7"]
        for side, original, fragment in zip(
            ("left", "right"), case.hits[0], case.data["chunks"], strict=True
        ):
            hit = confirmation[side]
            assert original["context"] == case.sources[hit["library_id"]].body
            assert original["context_offset"] == 3
            assert hit == dict(
                original, context=fragment["content"], context_offset=fragment["content"].index(hit["name"])
            )
        if whole:
            assert confirmation["left"]["context"] == case.sources["a"].body
            assert confirmation["left"]["context_offset"] == 3
        else:
            assert "未入选" not in str(confirmation) and "后文" not in str(confirmation)
        assert confirmation["left"]["column"] == 4 and confirmation["left"]["network_id"] == NET
        assert "ref" not in confirmation["left"] and "endpoint" not in confirmation["left"]
    assert materials["confirmation"]["pair_ref"] != result["confirmation"]["pair_ref"]


@pytest.mark.parametrize(
    "state,origin,expected",
    [
        ("pending", "model", "management"),
        ("pending", "user", "management"),
        ("different", "user", "different"),
        ("same", "user", "same"),
        ("same", "model", "same"),
    ],
)
def test_current_verdict_keeps_management_separate(case, state, origin, expected):
    case.row = (state, origin, "a", "b", "甲义", "乙义")
    result = case.service.ask(NET, QUESTION)
    info = result["confirmation"]
    assert info["status"] == expected and info["origin"] == origin
    assert "pair_ref" not in info and result["model_calls"] == 0
    assert info["left"]["name"] == "星河院" and info["right"]["name"] == "远山社"
    assert len(case.reads) == 1 and case.reads[0][0] == UUID(NET)
    if expected == "management":
        assert info["management_key"] == store.pair_key(info["left"], info["right"])
        assert "管理" in result["answer"] and result["grounding_status"] == "insufficient_evidence"
        assert not result["references"]
    else:
        assert result["grounding_status"] == "grounded"
        assert [r["library_id"] for r in result["references"]] == ["a", "b"]
        assert ("不同对象" if state == "different" else "同一对象") in result["answer"]


@pytest.mark.parametrize("error", [UndefinedTable, InsufficientPrivilege])
def test_no_schema_or_access_cannot_become_no_record(case, error):
    case.row = error("private detail")
    with pytest.raises(NetworkError, match="index-paused"):
        case.service.materials(NET, QUESTION)
    result = case.service.ask(NET, QUESTION)
    assert result["grounding_status"] == "failed" and result["model_calls"] == 0
    assert "confirmation" not in result and "private detail" not in str(result)


@pytest.mark.parametrize("change", ["network", "version", "digest", "location", "duplicate", "expired"])
def test_original_must_still_match_uniquely(case, monkeypatch, change):
    original = store._hits

    def changed(index, conn, snapshot, ref):
        rows = original(index, conn, snapshot, ref)
        if ref["library_id"] == "a":
            return rows
        if change == "expired":
            return []
        if change == "duplicate":
            return rows * 2
        update = {
            "network": {"network_id": OTHER},
            "version": {"version": 3},
            "digest": {"content_sha256": "c" * 64},
            "location": {"column": 1},
        }[change]
        return [dict(row, **update) for row in rows]

    monkeypatch.setattr(store, "_hits", changed)
    with pytest.raises(NetworkError, match="index-changed"):
        case.service.ask(NET, QUESTION)
    assert not case.reads


def test_approval_replaced_after_lookup(case, monkeypatch):
    def build(network):
        if not case.reads:
            return case.build
        mappings = dict(case.build["mappings"])
        mappings["a", "a"] = dict(mappings["a", "a"], recorded_at="reapproved")
        return dict(case.build, mappings=mappings)

    monkeypatch.setattr(case.service, "_build", build)
    with pytest.raises(NetworkError, match="index-changed"):
        case.service.materials(NET, QUESTION)
    assert case.reads


def test_none_from_get_after_invalidation_is_not_an_absence(case, monkeypatch):
    original = store._hits

    def expire(index, conn, snapshot, ref):
        if case.hits and ref["library_id"] == "b":
            return []
        return original(index, conn, snapshot, ref)

    monkeypatch.setattr(store, "_hits", expire)
    with pytest.raises(NetworkError, match="index-changed"):
        case.service.ask(NET, QUESTION)


def test_same_without_link_permission_cannot_be_reused(case, monkeypatch):
    def denied(self, network, left, right):
        return dict(decision="same", may_link=False, left=dict(mention=left), right=dict(mention=right))

    monkeypatch.setattr(store.EntityDecisionStore, "get", denied)
    with pytest.raises(NetworkError, match="index-changed"):
        case.service.ask(NET, QUESTION)


def test_only_relevant_decision_even_without_shared_clues(case):
    case.add("c", "旁观社编号A7，项目和金额。")
    case.sources["b"].body = case.sources["b"].body.replace("A7", "C9")
    case.data["chunks"][1]["content"] = case.data["chunks"][1]["content"].replace("A7", "C9")
    case.row = ("same", "user", "a", "b", None, None)
    result = case.service.ask(NET, QUESTION)
    assert result["confirmation"]["status"] == "same" and "旁观社" not in result["answer"]
    assert len(case.hits) == 1 and case.hits[0][1]["library_id"] == "b"


def test_explicit_identity_and_separate_listing(case):
    separate = case.service.materials(NET, "分别列出星河院的项目与远山社的金额")
    assert "confirmation" not in separate and not case.hits
    result = case.service.ask(NET, "星河院和远山社是否是同一机构？分别列依据。")
    assert result["confirmation"]["status"] == "pending" and result["model_calls"] == 0


@pytest.mark.parametrize("problem", ["truncated", "missing", "expired"])
def test_single_side_or_truncation_is_not_a_reason_to_link(case, problem):
    if problem == "missing":
        case.data["chunks"].pop()
    if problem == "expired":
        case.sources["b"].fields["lore_valid_until"] = "2000-01-01"
    result = case.service.ask(NET, QUESTION, evidence_chars=1 if problem == "truncated" else 4000)
    assert result["confirmation"]["status"] == "insufficient"
    assert not case.hits and not result["model_calls"]
    assert "pair_ref" not in result["confirmation"]


def test_same_positions_use_only_requested_network(case):
    case.row = ("same", "user", "a", "b", None, None)
    assert case.service.ask(NET, QUESTION)["confirmation"]["status"] == "same"
    case.build["network_id"] = OTHER
    for mapping in case.build["mappings"].values():
        mapping["network_id"] = OTHER
    case.row = None
    result = case.service.ask(OTHER, QUESTION)
    assert result["confirmation"]["status"] == "pending"
    assert result["confirmation"]["left"]["network_id"] == OTHER
    assert case.reads[0][1] == case.reads[-1][1]
    assert case.reads[0][0] == UUID(NET) and case.reads[-1][0] == UUID(OTHER)


def test_direct_facts_and_unrelated_alternatives_do_not_need_a_link(case):
    case.add("c", "北山院编号A7，项目为山桥，金额五万。")
    result = case.service.ask(NET, "项目和金额能否归给同一家机构？")
    assert not case.hits and not result["model_calls"]
    assert [ref["library_id"] for ref in result["references"]] == ["c"]
    assert "远山社" not in result["answer"]


def test_unrelated_question_does_not_prepare_or_read(case, monkeypatch):
    monkeypatch.setattr(case.service, "mention_candidates", None)
    found = case.service.materials(NET, "项目和金额是否需要合并为一列？")
    assert "confirmation" not in found and not case.reads and len(found["evidence"]) == 2


def test_same_name_two_positions_do_not_turn_into_direct_evidence(case):
    case.add("c", "星河院编号A7，金额五万。")
    result = case.service.ask(NET, "星河院的项目和星河院的金额是否属于同一机构？")
    assert result["confirmation"]["reasons"] == ["name:星河院"]
    assert [(x["library_id"], y["library_id"]) for x, y in case.hits] == [("a", "c")]


def test_same_without_current_evidence_is_not_a_question(case, monkeypatch):
    case.row = ("same", "user", "a", "b", None, None)
    monkeypatch.setattr(store.EntityDecisionStore, "get", lambda *args: None)
    with pytest.raises(NetworkError, match="index-changed"):
        case.service.materials(NET, QUESTION)


def test_endpoint_and_short_context_never_reach_store(case, monkeypatch):
    prepare = case.service.mention_candidates

    def with_endpoint(*args, **kwargs):
        data = prepare(*args, **kwargs)
        data["candidates"][0]["endpoint"] = dict(role="subject", article="wiki/a.md", position=0)
        return data

    monkeypatch.setattr(case.service, "mention_candidates", with_endpoint)
    result = case.service.ask(NET, QUESTION)
    assert result["confirmation"]["status"] == "pending"
    hit = case.hits[0][0]
    assert "endpoint" not in hit and "role" not in hit and "article" not in hit
    assert hit["context"].startswith("前文：") and hit["context"].endswith("后文。")


@pytest.mark.parametrize("change", ["network", "build", "context"])
def test_stale_preparation_cannot_trigger_a_question(case, monkeypatch, change):
    prepare = case.service.mention_candidates

    def stale(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if change == "network":
            result["network_id"] = OTHER
        elif change == "build":
            result["build_id"] = "previous"
        else:
            result["model_inputs"][0]["context"] = "星河院编号A7，项目为旧桥。"
        return result

    monkeypatch.setattr(case.service, "mention_candidates", stale)
    with pytest.raises(NetworkError, match="index-changed"):
        case.service.ask(NET, QUESTION)
    assert not case.hits


@pytest.mark.parametrize("boundary", ["。", ""])
def test_same_named_fragments_on_one_line_cite_the_decided_occurrence(case, boundary):
    # The existing materials key de-duplicates by source and line range.
    prefix = "星河院在别处。" + "甲" * 70 + boundary
    case.sources["a"].body = prefix + case.sources["a"].body
    case.data["chunks"].insert(0, dict(file_path="a", content=prefix))
    case.row = ("same", "user", "a", "b", None, None)
    result = case.service.ask(NET, QUESTION)
    if not boundary:
        assert result["grounding_status"] == "insufficient_evidence" and result["missing"]
        assert [ref["library_id"] for ref in result["references"]] == ["b"]
        assert "项目为星桥" not in str(result) and not case.hits
        return
    assert "项目为星桥" in result["references"][0]["text"]
    assert "星河院在别处" not in result["answer"]


def _zero_hop(case, question):
    calls = []

    def complete(request):
        calls.append(request.label)
        return SimpleNamespace(
            text='{"status":"answered","answer":"星河院项目星桥[E1]，远山社金额十万[E2]。"}', usage=None
        )

    case.service.model = SimpleNamespace(complete=complete)
    materials = case.service.materials(NET, question, max_hops=0)
    assert not calls
    answer = case.service.ask(NET, question, max_hops=0)
    assert answer["model_calls"] == len(calls)
    return materials, answer, calls


@pytest.mark.parametrize(
    "question,withdrawn",
    [
        pytest.param("星河院的项目与远山社的金额能否合并归属？分别列依据。", False, id="joint"),
        pytest.param("星河院的项目与远山社的金额能否合并归属？分别列依据。", True, id="joint-withdrawn"),
        pytest.param("星河院与远山社是否为同一机构？分别列项目和金额依据。", False, id="named"),
        pytest.param("星河院与远山社是否为同一机构？分别列项目和金额依据。", True, id="named-withdrawn"),
        pytest.param("星河院与远山社是否为同一机构，并请分别列项目和金额。", False, id="combined"),
        pytest.param("星河院 与 远山社 是否为同一机构，并请分别列 项目 和 金额。", False, id="spaces"),
        pytest.param("星河院与远山社是否属于同一机构，并请分别列项目和金额。", True, id="belongs-named"),
        pytest.param("星河院与远山社是否为不同机构？", False, id="different"),
        pytest.param("星河院的项目与远山社的金额是否属于同一机构？", True, id="belongs"),
    ],
)
def test_identity_before_output_format(case, question, withdrawn):
    # The whole-context equality below requires a complete, admitted single sentence.
    for chunk in case.data["chunks"]:
        chunk["content"] = "前文：" + chunk["content"]
        case.sources[chunk["file_path"]].body = chunk["content"]
    case.add("c", "北山院编号A7，项目为山桥，金额五万。")
    if withdrawn:
        case.row = ("pending", "user", "a", "b", None, None)
    materials, answer, calls = _zero_hop(case, question)
    assert not calls and "北山院" not in answer["answer"]
    assert answer["grounding_status"] == ("insufficient_evidence" if withdrawn else "pending_confirmation")
    assert [(x["library_id"], y["library_id"]) for x, y in case.hits] == [("a", "b")] * 2
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["network_id"] == NET and info["max_hops"] == 0
        assert (info["left"], info["right"]) == case.hits[0]
        if withdrawn:
            assert info["status"] == "management" and info["origin"] == "user"
            assert info["management_key"] == store.pair_key(*case.hits[0]) and "pair_ref" not in info
        else:
            assert info["status"] == "pending" and info["pair_ref"]


@pytest.mark.parametrize("side", [0, 1])
def test_missing_named_party_cannot_be_replaced(case, side):
    case.row = ("pending", "user", "a", "b", None, None)
    case.data["chunks"].pop(side)
    case.add("c", "北山院编号A7，项目为山桥，金额五万。")
    materials, answer, calls = _zero_hop(case, "星河院与远山社是否为同一机构，并请分别列项目和金额。")
    assert not calls and not case.hits and not case.reads
    assert answer["grounding_status"] == "insufficient_evidence" and not answer["references"]
    for response in (materials, answer):
        assert response["confirmation"]["status"] == "insufficient"
        assert "pair_ref" not in response["confirmation"]


@pytest.mark.parametrize(
    "question",
    [
        "不同机构的项目和金额分别是什么？",
        "星河院与远山社是否属于同一行业？",
        "星河院与远山社的项目和金额是否相同？",
    ],
    ids=["list", "industry", "attribute"],
)
def test_independent_facts_use_only_answer_model(case, question):
    materials, answer, calls = _zero_hop(case, question)
    assert calls == ["network-ask"] and not case.hits and not case.reads
    assert "confirmation" not in materials and "confirmation" not in answer
    assert answer["grounding_status"] == "grounded"
    assert [draft.library_id for _, draft in materials["evidence"]] == ["a", "b"]
    assert [ref["library_id"] for ref in answer["references"]] == ["a", "b"]


@pytest.mark.parametrize("long_name", ["新星河院", "星河院分院", "新星河院分院"])
@pytest.mark.parametrize("missing", [False, True])
def test_embedded_name_cannot_replace_a_party_or_bypass_withdrawal(case, monkeypatch, long_name, missing):
    if missing:
        case.data["chunks"].pop(0)
    case.add("c", long_name + "编号A7，项目为山桥。")
    case.data["entities"][-1]["entity_name"] = "星河院"
    # #519 may only see the short name in a clipped chunk.
    if long_name == "新星河院":
        case.data["chunks"][-1]["content"] = "星河院编号A7，项目为山桥。"
    elif long_name == "新星河院分院":
        case.data["entities"].append(dict(file_path="c", entity_name=long_name))

    get = store.EntityDecisionStore.get

    def decision(reader, network, left, right):
        case.row = ("pending" if left["library_id"] == "a" else "same", "user", "x", "y", None, None)
        return get(reader, network, left, right)

    monkeypatch.setattr(store.EntityDecisionStore, "get", decision)
    materials, answer, calls = _zero_hop(case, "星河院与远山社是否为同一机构？")
    assert not calls and not answer["references"]
    assert [(x["library_id"], y["library_id"]) for x, y in case.hits] == ([] if missing else [("a", "b")] * 2)
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == ("insufficient" if missing else "management")
        assert "pair_ref" not in info


def test_full_name_is_still_available_when_both_labels_match(case):
    case.add("c", "新星河院编号A7，项目为山桥。")
    case.data["entities"][-1]["entity_name"] = "星河院"
    case.data["entities"].append(dict(file_path="c", entity_name="新星河院"))
    materials, answer, calls = _zero_hop(case, "新星河院与远山社是否为同一机构？")
    assert not calls
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == "pending" and info["left"]["name"] == "新星河院"
        assert info["left"]["library_id"] == "c" and info["right"]["library_id"] == "b"


@pytest.mark.parametrize("second", [False, True])
def test_repeated_explicit_name_needs_two_positions(case, second):
    if second:
        case.add("c", "星河院编号A7，金额五万。")
    materials, answer, calls = _zero_hop(case, "星河院与星河院是否为同一机构？")
    assert not calls
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == ("pending" if second else "insufficient")
        if second:
            assert {info["left"]["library_id"], info["right"]["library_id"]} == {"a", "c"}


def test_nested_name_cannot_supply_both_requested_facts(case):
    case.add("c", "新星河院编号A7，项目为山桥，金额五万。")
    case.data["entities"][-1]["entity_name"] = "星河院"
    materials, answer, calls = _zero_hop(case, "星河院的项目和星河院的金额是否属于同一机构？")
    assert not calls and not case.hits
    for response in (materials, answer):
        assert response["confirmation"]["status"] == "insufficient"


def test_embedded_third_name_does_not_hide_two_withdrawn_positions(case):
    case.add("c", "星河院编号A7，金额五万。")
    case.add("d", "新星河院编号A7，金额一万。")
    case.data["entities"][-1]["entity_name"] = "星河院"
    case.row = ("pending", "user", "a", "c", None, None)
    materials, answer, calls = _zero_hop(case, "星河院与星河院是否为同一机构？")
    assert not calls
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == "management" and "pair_ref" not in info
        assert {info["left"]["library_id"], info["right"]["library_id"]} == {"a", "c"}


def test_only_retrieved_parties_can_answer_the_same_question(case):
    case.add("c", "北山院编号A7，项目为山桥，金额五万。")
    question = "星河院与远山社是否为同一机构，并请分别列项目和金额。"
    materials, answer, calls = _zero_hop(case, question)
    assert not calls and answer["grounding_status"] == "pending_confirmation"
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == "pending" and info["pair_ref"]
        assert [info[k]["library_id"] for k in ("left", "right")] == ["a", "b"]
        assert info["reasons"] == ["identifier:a7"]

    case.data["chunks"].pop(1)
    materials, answer, calls = _zero_hop(case, question)
    assert not calls and not answer["references"] and not answer["evidence"]
    assert answer["grounding_status"] == "insufficient_evidence"
    assert [draft.library_id for _, draft in materials["evidence"]] == ["a", "c"]
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == "insufficient" and "pair_ref" not in info
        assert "left" not in info and "right" not in info
    assert len(case.hits) == 2


@pytest.mark.parametrize("prefix", ["新远山社编号A7，", "远山社分院编号A7。", "新远山社与"])
def test_only_standalone_occurrence_after_long_name_is_bound(case, prefix):
    case.sources["b"].body = prefix + case.sources["b"].body[3:]
    case.data["chunks"][1]["content"] = prefix + case.data["chunks"][1]["content"]
    case.row = ("pending", "user", "a", "b", None, None)
    materials, answer, calls = _zero_hop(case, "星河院和远山社是否相同？")
    assert not calls and len(case.hits) == 2
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == "management" and "pair_ref" not in info
        assert info["right"]["column"] == len(prefix) + 1
        assert info["right"]["end_column"] == len(prefix) + 4


@pytest.mark.parametrize(
    "separator", ["，", "，并请", ",", "? ", "；", ";", "。", ":", "：", " ", "", "并请"]
)
@pytest.mark.parametrize("withdrawn", [False, True])
def test_joint_attribution_before_formatting(case, separator, withdrawn):
    case.add("c", "北山院编号A7，项目为山桥，金额五万。")
    if withdrawn:
        case.row = ("pending", "user", "a", "b", None, None)
    question = "星河院的项目与远山社的金额能否合并归属" + separator + "分别列依据。"
    materials, answer, calls = _zero_hop(case, question)
    assert not calls and not answer["references"]
    assert answer["grounding_status"] == ("insufficient_evidence" if withdrawn else "pending_confirmation")
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["question"] == question
        assert (info["left"]["library_id"], info["right"]["library_id"]) == ("a", "b")
        if withdrawn:
            assert info["status"] == "management" and info["origin"] == "user"
            assert "pair_ref" not in info and info["management_key"]
        else:
            assert info["status"] == "pending" and info["pair_ref"]


@pytest.mark.parametrize(
    "question",
    [
        "不同机构的项目和金额，分别列依据。",
        "星河院与远山社的项目和金额是否不同，并请分别列依据。",
        "星河院与远山社的项目和金额是否相同分别列依据。",
        "项目和金额不要合并，分别列依据。",
        "星河院的项目与远山社的金额不要合并归属，并请分别给出依据。",
        "星河院的项目与远山社的金额不能合并归属，并请分别给出依据。",
        "星河院的项目与远山社的金额不可以合并归属，并请分别给出依据。",
        "星河院的项目与远山社的金额不应合并归属，并请分别给出依据。",
        "星河院的项目与远山社的金额不允许合并归属，并请分别给出依据。",
        "星河院的项目与远山社的金额，请不再合并归属。",
        "星河院的项目与远山社的金额不 能 合并 归属。",
        "星河院的项目与远山社的金额是否相同，并请分别说明依据。",
    ],
)
def test_formatting_alone_does_not_request_identity(case, question):
    materials, answer, calls = _zero_hop(case, question)
    assert calls == ["network-ask"] and not case.reads
    assert all("confirmation" not in response for response in (materials, answer))
    assert [ref["library_id"] for ref in answer["references"]] == ["a", "b"]


@pytest.mark.parametrize(
    "predicate,suffix",
    [
        ("能否合并归属", "，并请分别给出依据"),
        ("能否合并归属", "，并请分别说明依据"),
        ("能否合并归属", "分别核实来源"),
        ("能否合并归属", " 请各自附上原文"),
        ("能不能合并归属", "，并请分别给出依据"),
        ("可不可以合并归属", "，并请分别说明依据"),
        ("能 不 能 合并 归属", "分别列依据"),
        ("合并归属", "，并请分别给出依据"),
    ],
)
@pytest.mark.parametrize("withdrawn", [False, True])
def test_joint_request_survives_followup_instruction(case, predicate, suffix, withdrawn):
    case.add("c", "北山院编号A7，项目为山桥，金额五万。")
    if withdrawn:
        case.row = ("pending", "user", "a", "b", None, None)
    q = "星河院的项目与远山社的金额" + predicate + suffix + "。"
    materials, answer, calls = _zero_hop(case, q)
    assert not calls and not answer["references"]
    assert [(a["library_id"], b["library_id"]) for a, b in case.hits] == [("a", "b")] * 2
    for response in (materials, answer):
        info = response["confirmation"]
        assert info["status"] == ("management" if withdrawn else "pending")
        assert ("pair_ref" in info) != withdrawn
        assert info["question"] == q
