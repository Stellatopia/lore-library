"""#551 compares only this request's verified relation endpoints. All external services are synthetic."""

import json
from copy import deepcopy
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest
from network.test_query import (
    apply_relation_article,
    build_network,
    data_for,
    prepared_world,
    relation_article_text,
    uploaded,
)
from network.test_query import (
    fake_lightrag as fake_lightrag,
)
from network.test_query import (
    model as model,
)
from network.test_query import (
    model_server as model_server,
)
from network.test_query import (
    network_db as network_db,
)
from psycopg.conninfo import make_conninfo

from lore_library.knowledge.llm import ModelError, ModelResponse
from lore_library.network.query import NetworkQueryService
from lore_library.network.service import NetworkError

LEFT, RIGHT = "北星研究院", "北星所"
STATES = {
    "甲院": "confirmed",
    "乙院": "different",
    "丙院": "pending",
    "丁院": "revoked",
    "戊院": "invalid",
    "己院": None,
}
LIMITS = {"expansion_budget": 200, "result_budget": 40}
QUESTION = "仅用于检索的合成问题"


def fixed_revision(net, build):
    """Only for a synthetic decision set that stays fixed throughout the query."""
    return 0


@pytest.fixture
def comparison(tmp_path, monkeypatch, network_db, fake_lightrag):
    network_db.migrate()
    with prepared_world(tmp_path, monkeypatch) as world:
        sources = []
        for key, names in (("a", [LEFT]), ("b", [RIGHT, *STATES])):
            library = world.libraries[key]["id"]
            lines = [f"{name}编号为{'NS37' if name in (LEFT, RIGHT) else '未公开值'}。" for name in names]
            raw = uploaded(world.client, library, "units.md", ("\n".join(lines) + "\n").encode())
            path = raw["path"]
            sources.append((library, path))
            article = relation_article_text(
                "机构记录",
                "".join(f"{n}[^k{i}]。" for i, n in enumerate(names, 1)),
                [path],
                [(f"k{i}", line, path, i, i) for i, line in enumerate(lines, 1)],
                [
                    dict(
                        subject=name,
                        subject_type="unit",
                        verb="has",
                        object="编号",
                        object_type="field",
                        evidence=f"k{i}",
                    )
                    for i, name in enumerate(names, 1)
                ],
            )
            apply_relation_article(world, key, "wiki/topics/units.md", article)
        setup = build_network(world, network_db, fake_lightrag)
        network = setup["network"]["id"]
        paths = [setup["by_path"][source]["file_source"] for source in sources]
        fake_lightrag.script(data_for(fake_lightrag, paths))
        libraries = world.client.app.state.libraries
        readonly = make_conninfo(network_db.runtime_dsn, options="-c default_transaction_read_only=on")
        service = NetworkQueryService(readonly, libraries, setup["lightrag"], model=Mock(), max_hops=3)
        materials = service.materials(network, QUESTION)
        assert materials["evidence"]
        original = deepcopy(materials)

        def state():
            return (
                [libraries.get(lib).revision() for lib, _ in sources],
                setup["index"].status(network),
                deepcopy(fake_lightrag.docs),
            )

        before = state()
        monkeypatch.setattr(
            service.lightrag, "_request", Mock(side_effect=AssertionError("unexpected retrieval"))
        )

        def decision(net, build, left, right):
            assert (net, build) == (network, materials["build_id"])
            assert left["endpoint"]["type"] == right["endpoint"]["type"]
            assert left["version"] and right["endpoint"]["article_sha256"]
            if {left["name"], right["name"]} == {LEFT, RIGHT}:
                return "unjudged"
            return STATES.get(right["name"], "pending")

        decision.revision = fixed_revision

        def run(**kwargs):
            options = {**LIMITS, "max_hops": 2, "decision_for": decision, **kwargs}
            return service.infer_pairs(network, QUESTION, options.pop("materials", materials), **options)

        yield service, run, materials, network
        assert state() == before and materials == original


def same(pair):
    return {
        "decision": "same",
        "basis": "双方原文均记载机构编号 NS37。",
        **{
            k: {"ref": v["ref"], "quote": v["context"], "meaning": v["mention"] + "为该机构的名称"}
            for k, v in pair.items()
        },
    }


def reply(rows):
    return ModelResponse(json.dumps(rows, ensure_ascii=False), None, {})


def test_only_unjudged_verified_pair_reaches_model(comparison, model, model_server):
    service, run, materials, network = comparison
    mentions = service.mention_candidates(network, QUESTION, materials, **LIMITS)
    pair = {
        side: next(m for m in mentions["model_inputs"] if m["mention"] == name)
        for side, name in (("left", LEFT), ("right", RIGHT))
    }
    service.model, marker = model
    model_server.script.append(reply([same(pair)]).text)
    result = run()
    assert result["requested_pairs"] == result["model_calls"] == len(model_server.received) == 1
    assert marker.exists()
    messages = model_server.received[0]["body"]["messages"]
    assert json.loads(messages[-1]["content"]) == [pair]
    assert all(v not in str(messages) for v in (network, QUESTION, "未公开值", *STATES))
    (answer,) = result["pairs"]
    assert (answer["network_id"], answer["build_id"]) == (network, materials["build_id"])
    assert answer["inferred_here"] and answer["basis"] == same(pair)["basis"]
    assert answer["left"]["library_id"] != answer["right"]["library_id"]
    for key, payload in pair.items():
        item = answer[key]
        assert item["meaning"] and item["quote"] == payload["context"]
        assert item["endpoint"]["role"] == "subject" and item["line"] == item["column"] == 1
        raw = service.libraries.get(item["library_id"]).source(item["source_id"])
        assert raw.decode().splitlines()[0] == item["quote"]

    assert not run(decision_for=lambda *_: "pending")["pairs"]
    assert len(model_server.received) == 1


def test_no_call_without_scope_or_budget(comparison):
    service, run, materials, _ = comparison
    for args in (
        {"max_hops": 0},
        {"decision_for": None},
        {"decision_for": lambda *_: None},
        {"decision_for": Mock(side_effect=TimeoutError)},
        {"materials": dict(materials, items=[])},
        {"result_budget": 0},
        {"expansion_budget": 0},
        {"evidence_chars": 1},
    ):
        assert run(**args)["model_calls"] == 0
    for field in ("network_id", "build_id"):
        with pytest.raises(NetworkError, match="index-changed"):
            run(materials=dict(materials, **{field: "foreign"}))
    with pytest.raises(NetworkError, match="invalid-input"):
        run(max_hops=4)
    for name in ("evidence_chars", "result_budget", "expansion_budget"):
        with pytest.raises(ValueError, match=name):
            run(**{name: True})
    service.model.complete.assert_not_called()
    service.model = None
    assert not run()["pairs"] and materials["evidence"]


@pytest.mark.parametrize("keep_other", [False, True])
def test_recheck_pending_before_dispatch(comparison, keep_other):
    service, run, _, _ = comparison
    pending = False

    def decide(net, build, left, right):
        nonlocal pending
        names = left["name"], right["name"]
        if names == (LEFT, RIGHT):
            return "pending" if pending else "unjudged"
        if names == (LEFT, "甲院"):
            pending = True  # The earlier pair changed while we inspected a later one.
            if keep_other:
                return "unjudged"
        return "different"

    decide.revision = lambda *_: int(pending)
    service.model.complete.return_value = reply([])
    result = run(decision_for=decide)
    assert pending and result["pairs"] == []
    if not keep_other:
        assert result["model_calls"] == result["requested_pairs"] == 0
        service.model.complete.assert_not_called()
        return
    assert result["model_calls"] == result["requested_pairs"] == 1
    service.model.complete.assert_called_once()
    prompt = service.model.complete.call_args.args[0].prompt
    (pair,) = json.loads(prompt)
    assert (pair["left"]["mention"], pair["right"]["mention"]) == (LEFT, "甲院")
    assert RIGHT not in prompt


def test_invalid_model_answers_and_timeout_never_publish_a_pair(comparison):
    service, run, materials, _ = comparison
    complete = service.model.complete

    def respond(request):
        (pair,) = json.loads(request.prompt)
        valid = same(pair)
        other = dict(valid, decision="different")
        answers = {
            "different": [other],
            "unsure": [dict(valid, decision="unsure")],
            "unlisted": [dict(valid, right=dict(valid["right"], ref="M999"))],
            "wrong-quote": [dict(valid, left=dict(valid["left"], quote="虚构"))],
            "off-position": [dict(valid, right=dict(valid["right"], quote="NS37"))],
            "blank": [dict(valid, basis="  ")],
            "conflict": [valid, other],
            "reverse": [valid, dict(other, left=other["right"], right=other["left"])],
        }
        if error == "timeout":
            raise ModelError("runtime-timeout", "synthetic")
        if error in ("different-first", "same-first"):
            decisions = ('"decision": "different"', '"decision": "same"')
            if error == "same-first":
                decisions = decisions[::-1]
            text = reply([valid]).text.replace('"decision": "same"', ", ".join(decisions))
            assert text.count('"decision"') == 2
            return ModelResponse(text, None, {})
        if error == "malformed":
            return ModelResponse("{", None, {})
        return reply(answers[error])

    complete.side_effect = respond
    for error in (
        "different",
        "unsure",
        "unlisted",
        "wrong-quote",
        "off-position",
        "blank",
        "conflict",
        "different-first",
        "same-first",
        "reverse",
        "timeout",
        "malformed",
    ):
        complete.reset_mock()
        result = run()
        assert result["pairs"] == [] and result["model_calls"] == 1 and materials["evidence"], error
        complete.assert_called_once()


def test_budgets_include_candidate_checks_and_the_full_single_request(comparison):
    service, run, materials, network = comparison
    service.model.complete.return_value = reply([])
    candidates = service.mention_candidates(network, QUESTION, materials, **LIMITS)
    checked = candidates["checked_candidates"]
    exhausted = run(expansion_budget=checked)
    assert exhausted["checked_candidates"] == checked and exhausted["truncated_by"] == "expansion_budget"
    assert exhausted["model_calls"] == 0
    service.model.complete.assert_not_called()

    def available(*args):
        return "unjudged"

    available.revision = fixed_revision
    wide = run(decision_for=available)
    request = service.model.complete.call_args.args[0]
    assert wide["requested_pairs"] == len(json.loads(request.prompt)) == LIMITS["result_budget"]
    assert wide["model_calls"] == 1 and wide["truncated_by"] == "result_budget"
    cost = len(request.system) + len(request.prompt)
    clipped = run(decision_for=available, evidence_chars=cost - 1)
    shortened = service.model.complete.call_args.args[0]
    assert clipped["requested_pairs"] == wide["requested_pairs"] - 1
    assert (
        clipped["truncated_by"] == "evidence_chars" and len(shortened.system) + len(shortened.prompt) < cost
    )
    assert service.model.complete.call_count == 2

    # Two genuine refs sent in different pairs cannot authorize an unrequested third pair.
    def splice(request):
        rows = json.loads(request.prompt)
        return reply([same({"left": rows[0]["right"], "right": rows[1]["right"]})])

    service.model.complete.side_effect = splice

    def only_left(net, build, a, b):
        return "unjudged" if a["name"] == LEFT else "pending"

    only_left.revision = fixed_revision
    assert run(decision_for=only_left)["pairs"] == []


def test_recheck_decisions_and_admission_after_model(comparison, monkeypatch):
    service, run, materials, _ = comparison
    pending = False

    def decide(net, build, left, right):
        if not pending and (left["name"], right["name"]) == (LEFT, RIGHT):
            return "unjudged"
        return "pending"

    def change(request):
        nonlocal pending
        pending = True
        return reply([same(json.loads(request.prompt)[0])])

    decide.revision = lambda *_: int(pending)
    service.model.complete.side_effect = change
    assert not run(decision_for=decide)["pairs"]
    assert run(decision_for=decide)["model_calls"] == 0
    service.model.complete.assert_called_once()
    build = service._build

    def revoke(request):
        monkeypatch.setattr(service, "_build", lambda net: dict(build(net), approved_paths={}))
        return reply([same(json.loads(request.prompt)[0])])

    service.model.complete.side_effect = revoke
    with pytest.raises(NetworkError, match="index-changed"):
        run()
    assert materials["evidence"]


def test_library_drift_during_decision_lookup_stops_before_model(comparison, monkeypatch):
    service, run, materials, _ = comparison
    changed = False

    def drift(net, build, left, right):
        nonlocal changed
        if not changed:
            library = service.libraries.get(left["library_id"])
            revision = library.revision()
            patch.setattr(library, "revision", lambda: revision + 1)
            changed = True
        return "unjudged"

    drift.revision = fixed_revision
    with monkeypatch.context() as patch:
        with pytest.raises(NetworkError, match="index-changed"):
            run(decision_for=drift)
    service.model.complete.assert_not_called()
    assert changed and materials["evidence"]


@pytest.mark.parametrize("keep_last", [False, True])
def test_earlier_pair_changes_during_last_check(comparison, keep_last):
    service, run, _, _ = comparison
    first, last = (LEFT, RIGHT), (LEFT, "甲院")
    visits = 0

    def decide(net, build, left, right):
        nonlocal visits
        pair = left["name"], right["name"]
        if pair == first:
            return "unjudged" if visits < 2 else "pending"
        if pair == last:
            visits += 1
            return "unjudged" if visits == 1 or keep_last else "pending"
        return "different"

    decide.revision = lambda *_: int(visits >= 2)
    service.model.complete.side_effect = lambda req: reply([same(p) for p in json.loads(req.prompt)])
    result = run(decision_for=decide)
    assert visits >= 2
    assert result["model_calls"] == service.model.complete.call_count == int(keep_last)
    assert result["requested_pairs"] == len(result["pairs"]) == int(keep_last)
    if keep_last:
        (row,) = json.loads(service.model.complete.call_args.args[0].prompt)
        assert (row["left"]["mention"], row["right"]["mention"]) == last
        assert RIGHT not in service.model.complete.call_args.args[0].prompt


@pytest.mark.parametrize("unstable", [False, True])
def test_decision_revision_invalidates_the_whole_read(comparison, unstable):
    service, run, materials, network = comparison
    first, last = (LEFT, RIGHT), (LEFT, "甲院")

    class Decisions:
        version = 0
        reads = 0

        def revision(self, net, build):
            assert (net, build) == (network, materials["build_id"])
            return self.version

        def __call__(self, net, build, left, right):
            pair = left["name"], right["name"]
            if pair == first:
                return "pending" if self.version else "unjudged"
            if pair == last:
                self.reads += 1
                if self.reads == 2 or (unstable and self.reads > 2):
                    self.version += 1
                return "unjudged"
            return "different"

    reader = Decisions()
    service.model.complete.return_value = reply([])
    result = run(decision_for=reader)
    assert reader.reads == 3
    assert result["model_calls"] == result["requested_pairs"] == int(not unstable)
    if unstable:
        service.model.complete.assert_not_called()
    else:
        service.model.complete.assert_called_once()
        (row,) = json.loads(service.model.complete.call_args.args[0].prompt)
        assert (row["left"]["mention"], row["right"]["mention"]) == last


def test_admission_changed_during_final_pair_read_stops_dispatch(comparison, monkeypatch):
    service, run, _, _ = comparison
    build = service._build
    visits = 0

    def decide(net, generation, left, right):
        nonlocal visits
        pair = left["name"], right["name"]
        if pair == ("甲院", "乙院"):
            visits += 1
            if visits == 2:
                monkeypatch.setattr(service, "_build", lambda net: dict(build(net), approved_paths={}))
            return "unjudged"
        return "unjudged" if pair == (LEFT, RIGHT) else "different"

    decide.revision = fixed_revision
    service.model.complete.return_value = reply([])
    with pytest.raises(NetworkError, match="index-changed"):
        run(decision_for=decide)
    service.model.complete.assert_not_called()


def test_no_dispatch_on_unverifiable_decision_revision(comparison):
    service, run, _, _ = comparison

    def open_pair(*args):
        return "unjudged"

    for revision in (None, Mock(return_value=None), Mock(side_effect=TimeoutError)):
        if revision is not None:
            open_pair.revision = revision
        result = run(decision_for=open_pair)
        assert result["model_calls"] == result["requested_pairs"] == 0
        assert result["pairs"] == []
    service.model.complete.assert_not_called()


@pytest.mark.parametrize("blocked", [RIGHT, "甲院"])
def test_revision_covers_both_pairs_through_final_admission(comparison, monkeypatch, blocked):
    service, run, _, _ = comparison
    build = service._build
    visits = 0
    pending = False

    def decide(net, generation, left, right):
        nonlocal visits
        if left["name"] != LEFT or right["name"] not in (RIGHT, "甲院"):
            return "different"
        if right["name"] == "甲院":
            visits += 1
        return "pending" if pending and right["name"] == blocked else "unjudged"

    def last_check(net):
        nonlocal pending
        if visits == 2:
            pending = True  # Both decisions were read before this source check.
        return build(net)

    def capture(request):
        assert pending
        (row,) = json.loads(request.prompt)
        assert blocked not in request.prompt
        assert row["right"]["mention"] == ("甲院" if blocked == RIGHT else RIGHT)
        return reply([same(row)])

    decide.revision = lambda *_: int(pending)
    monkeypatch.setattr(service, "_build", last_check)
    service.model.complete.side_effect = capture
    result = run(decision_for=decide)
    assert result["requested_pairs"] == result["model_calls"] == len(result["pairs"]) == 1
    service.model.complete.assert_called_once()


@pytest.mark.parametrize("order", ["reverse-first", "reverse-second", "same-both"])
def test_mixed_direction_answers_never_authorize_the_pair(comparison, order):
    """A conflict or a second reading in either direction cannot establish identity."""
    service, run, _, _ = comparison
    shape = {
        "reverse-first": "先反序后正序",
        "reverse-second": "先正序后反序",
        "same-both": "两次正序",
    }[order]

    def respond(request):
        (pair,) = json.loads(request.prompt)
        forward = same(pair)
        swapped = {
            "decision": "different",
            "basis": f"顺序颠倒的回答（{shape}）",
            "left": {"ref": pair["right"]["ref"], "quote": pair["right"]["context"], "meaning": "右侧释义"},
            "right": {"ref": pair["left"]["ref"], "quote": pair["left"]["context"], "meaning": "左侧释义"},
        }
        rows = {
            "reverse-first": [swapped, forward],
            "reverse-second": [forward, swapped],
            "same-both": [forward, dict(forward, basis=f"重复的同一方向回答（{shape}）")],
        }[order]
        return reply(rows)

    service.model.complete.side_effect = respond
    result = run()
    assert result["pairs"] == [] and result["model_calls"] == 1
    service.model.complete.assert_called_once()


def test_source_revoked_during_the_last_revision_read_stops_dispatch(comparison, network_db):
    """A mapping revoked while the final revision is read cannot reach the model request.

    Both pairs stay unjudged and the decision revision reads 0 throughout; a separate
    PostgreSQL writer flips the first pair's left endpoint to pending inside the second
    revision read and only returns after a read-only connection confirms it. The dispatch
    must recheck admission after that read and withhold the batch.
    """
    service, run, materials, network = comparison
    mentions = service.mention_candidates(network, QUESTION, materials, **LIMITS)
    left = next(c for c in mentions["candidates"] if c["name"] == LEFT)
    readonly = make_conninfo(network_db.runtime_dsn, options="-c default_transaction_read_only=on")
    reads = {"count": 0}

    def revision(net, build):
        reads["count"] += 1
        if reads["count"] == 2:
            with psycopg.connect(network_db.runtime_dsn, autocommit=True) as conn:
                conn.execute(
                    "UPDATE public.network_source SET status = 'pending' "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                    (UUID(network), left["library_id"], left["source_id"]),
                )
            with psycopg.connect(readonly) as conn:
                (status,) = conn.execute(
                    "SELECT status FROM public.network_source "
                    "WHERE network_id = %s AND library_id = %s AND source_id = %s",
                    (UUID(network), left["library_id"], left["source_id"]),
                ).fetchone()
            assert status == "pending"
        return 0

    def decide(net, build, a, b):
        return "unjudged"

    decide.revision = revision
    sent = Mock()
    sent.complete.side_effect = AssertionError("revoked source reached the model")
    service.model = sent
    with pytest.raises(NetworkError, match="index-changed"):
        run(decision_for=decide)
    sent.complete.assert_not_called()
    assert reads["count"] == 2
