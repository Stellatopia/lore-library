"""#644. No identity model, database or network service."""

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from lore_library.files_mentions import Mention, SourceRef
from lore_library.network.candidates import prepare_mentions
from lore_library.network.query import _provenance
from lore_library.network.query_confirmation import plan_confirmation, plan_prepared, position


def test_two_independent_hits_only_ask_for_joint_attribution():
    # Stub only the already verified documents. Run the #519 fragment and
    # position checks against the two separate accepted retrieval hits.
    documents, sources, items, allowed = {}, {}, [], set()
    for lib, text in (("a", "星河院编号A7，支出十万。"), ("b", "远山社编号A7，收入二十万。")):
        ref = SourceRef(lib, lib, 1, lib * 64, "raw/a.md")
        allowed.add(ref)
        documents[lib] = {"library_id": lib, "kind": "raw"}
        source = SimpleNamespace(
            **asdict(ref),
            library=lib,
            library_name=lib,
            library_title=lib,
            mapping=asdict(ref),
            status="current",
            fields={},
            kind="raw",
            body=text,
        )
        sources[lib] = source
        items.append(
            dict(
                status="accepted",
                section="chunks",
                file_sources=[lib],
                provenance=[_provenance(source)],
                text=text,
            )
        )
        items.append(dict(status="accepted", section="entities", file_sources=[lib], entity_name=text[:3]))

    class Library:
        def revision(self):
            return 1

    service = SimpleNamespace(
        _library_info=lambda lib, cache: (Library(), None, None),
        _verified_document=lambda path, build, cache: sources[path],
    )
    build = dict(network_id="n", build_id="1", documents=documents, selected=set(documents))
    prepared = prepare_mentions(service, build, items, "项目收支", 40, 10, 2000)
    args = dict(allowed=allowed, decisions={})
    separate = plan_prepared(prepared, required=None, **args)
    assert [(m.name, m.line, m.column) for m in separate.independent] == [("星河院", 1, 1), ("远山社", 1, 1)]
    assert not separate.pending and separate.question is None

    required = (["M1"], ["M2"])
    joint = plan_prepared(prepared, required=required, **args)
    assert joint.independent == separate.independent
    assert joint.question.reasons == ("identifier:a7",)
    assert set(joint.question.left + joint.question.right) == set(separate.independent)
    assert not joint.confirmed
    assert plan_prepared({**prepared, "truncated": True}, required=required, **args).question is None
    restricted = plan_prepared(
        prepared, required=required, allowed={separate.independent[0].source}, decisions={}
    )
    assert restricted.independent == separate.independent[:1]
    assert not restricted.pending and restricted.question is None


def mention(lib, text, line=1):
    name = text.split("，")[0]
    return Mention(SourceRef(lib, lib, 1, lib * 64, "raw/a.md"), name, line, 1, len(name) + 1, text, 0)


def plan(left, right, *, extra=(), decisions=None, allowed=None):
    hits = [*left, *right, *extra]
    return plan_confirmation(
        hits,
        required=(left, right),
        decisions=decisions or {},
        allowed={m.source for m in hits} if allowed is None else allowed,
    )


def test_alias_and_industry_and_incidental_homonym():
    a = mention("a", "星河研究院，简称星研。")
    b = mention("b", "星研，行业：光学。")
    incidental = mention("c", "星研，行业：光学。")
    result = plan([a], [b], extra=[incidental])
    assert result.question.reasons == ("abbreviation:星研",)
    assert result.pending == (result.question,)
    assert result.independent == (a, b, incidental)
    other = mention("a", "远山社，行业：光学。")
    assert plan([other], [b], extra=[incidental]).question is None
    assert plan([a], []).question is None
    assert plan([a], [replace(b, source=a.source, line=2)]).question is None


@pytest.mark.parametrize("decision", ["different", "revoked", "blocked", "same"])
def test_decisions_apply_to_both_orders_and_duplicate_citations(decision):
    a, b = mention("a", "星研，支出十万。"), mention("b", "星研，收入二十万。")
    key = frozenset((position(b), position(a)))
    cited = replace(a, article="wiki/x.md", citation="k1")
    result = plan([b], [cited, a], decisions={key: decision})
    assert not result.pending and result.question is None
    assert bool(result.confirmed) == (decision == "same")
    assert result.independent == (b, cited, a)


def test_scope_filters_hidden_and_changed_snapshots_before_screening():
    a, b = mention("a", "星研，支出十万。"), mention("b", "星研，收入二十万。")
    for scope in (set(), {a.source}, {a.source, replace(b.source, version=2)}):
        result = plan([a], [b], allowed=scope)
        assert result.independent == ((a,) if a.source in scope else ())
        assert not result.pending and not result.confirmed and result.question is None


def test_only_one_question_and_none_when_an_alternative_is_confirmed():
    a, b, c = (mention(lib, "星研，项目收入。") for lib in "abc")
    result = plan([a], [b, c])
    assert len(result.pending) == 2
    assert result.question == result.pending[0]
    result = plan([a], [b, c], decisions={frozenset((position(a), position(c))): "same"})
    assert result.confirmed and result.pending and result.question is None


def test_same_position_covers_both_facts_and_old_decision_cannot_link_new_version():
    a, b = mention("a", "星研，支出十万。"), mention("b", "星研，收入二十万。")
    duplicate = replace(a, article="wiki/other.md", citation="x")
    assert plan([a], [duplicate, b]).question is None
    new = replace(b, source=replace(b.source, version=2))
    old = frozenset((position(a), position(b)))
    result = plan([a], [new], decisions={old: "same"})
    assert not result.confirmed
    assert result.question is not None


def test_same_without_shared_clues_prevents_an_unnecessary_question():
    a, b = mention("a", "星河院，支出十万。"), mention("b", "远山社，收入二十万。")
    key = frozenset((position(a), position(b)))
    result = plan([a], [b], decisions={key: "same"})
    assert [(p.left, p.right) for p in result.confirmed] == [((a,), (b,))]
    assert not result.pending and result.question is None

    alternative = mention("c", "星河院，收入三十万。")
    result = plan([a], [b, alternative], decisions={key: "same"})
    assert result.confirmed and result.pending[0].right == (alternative,)
    assert result.question is None


def test_same_requires_both_current_authorized_positions():
    a, b = mention("a", "星河院，支出十万。"), mention("b", "远山社，收入二十万。")
    key = frozenset((position(a), position(b)))
    changed = replace(b, source=replace(b.source, version=2))
    for result in (
        plan([a], [b], decisions={key: "revoked"}),
        plan([a], [b], decisions={key: "same"}, allowed={a.source}),
        plan([a], [changed], decisions={key: "same"}),
        plan([a], [], extra=[b], decisions={key: "same"}),
    ):
        assert not result.confirmed and not result.pending and result.question is None
