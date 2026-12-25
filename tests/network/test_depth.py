"""Service-fixed knowledge-network max hops and per-request depth validation (issue #423).

No database, LightRAG or model is reached: the validation entry is exercised directly, and an
invalid request is shown to fail before the build, any library read, retrieval or model call.
"""

from __future__ import annotations

import pytest

from lore_library.config import DEFAULT_NETWORK_MAX_HOPS, NETWORK_MAX_HOPS_VARIABLE
from lore_library.network.query import NetworkQueryService
from lore_library.network.service import NetworkError

NETWORK_ID = "00000000-0000-0000-0000-000000000001"
QUESTION = "velunara7 的合成盘点结果是什么？"


class _NotReached(Exception):
    pass


class SpyLibraries:
    def __init__(self):
        self.gets = 0

    def get(self, library_id):
        self.gets += 1
        raise _NotReached


class SpyLightRAG:
    def __init__(self):
        self.calls = 0

    def query_data(self, *args, **kwargs):
        self.calls += 1
        raise _NotReached


class SpyModel:
    def __init__(self):
        self.calls = 0

    def complete(self, *args, **kwargs):
        self.calls += 1
        raise _NotReached


def make_query(*, max_hops=None):
    libraries, lightrag, model = SpyLibraries(), SpyLightRAG(), SpyModel()
    query = NetworkQueryService(
        "postgresql://unused@127.0.0.1:1/unused",
        libraries,
        lightrag,
        model=model,
        max_hops=max_hops,
    )
    return query, libraries, lightrag, model


@pytest.fixture(autouse=True)
def _clean_network_hops(monkeypatch):
    monkeypatch.delenv(NETWORK_MAX_HOPS_VARIABLE, raising=False)


def test_the_service_limit_defaults_to_three():
    query, *_ = make_query()
    assert query.max_hops == DEFAULT_NETWORK_MAX_HOPS == 3


def test_the_service_limit_comes_from_the_environment_and_stays_fixed_on_the_instance(monkeypatch):
    monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, "7")
    query, *_ = make_query()
    assert query.max_hops == 7
    monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, "0")
    assert query.max_hops == 7
    assert query.validate_max_hops(4) == 4
    assert query.validate_max_hops(7) == 7
    with pytest.raises(NetworkError) as raised:
        query.validate_max_hops(8)
    assert raised.value.reason == "invalid-input"
    assert raised.value.detail == "max_hops must be an integer from 0 to 7"


def test_an_explicit_limit_overrides_the_environment(monkeypatch):
    monkeypatch.setenv(NETWORK_MAX_HOPS_VARIABLE, "3")
    query, *_ = make_query(max_hops=1)
    assert query.max_hops == 1


@pytest.mark.parametrize(
    ("limit", "requested", "expected"),
    [
        (None, None, 0),
        (None, 0, 0),
        (None, 3, 3),
        (7, 4, 4),
        (7, 7, 7),
        (2, 0, 0),
        (2, 2, 2),
        (0, 0, 0),
    ],
)
def test_requested_depth_default_zero_and_limit_pass_through_the_public_entries(
    monkeypatch, limit, requested, expected
):
    query, *_ = make_query(max_hops=limit)
    kwargs = {} if requested is None else {"max_hops": requested}
    assert query.validate_max_hops(**kwargs) == expected

    reached = []

    def build(network_id):
        reached.append(network_id)
        raise _NotReached

    monkeypatch.setattr(query, "_build", build)
    for entry in (query.materials, query.ask):
        with pytest.raises(_NotReached):
            entry(NETWORK_ID, QUESTION, **kwargs)
    assert reached == [NETWORK_ID, NETWORK_ID]


@pytest.mark.parametrize(
    ("limit", "bad"),
    [
        (3, -1),
        (3, 1.0),
        (3, 0.0),
        (3, 1.5),
        (3, True),
        (3, False),
        (3, "0"),
        (3, "1"),
        (3, None),
        (3, 4),
        (7, 8),
        (2, 3),
        (0, 1),
    ],
    ids=[
        "negative",
        "float",
        "zero-float",
        "fraction",
        "true",
        "false",
        "string-zero",
        "string-one",
        "none",
        "over-default",
        "over-seven",
        "over-custom",
        "over-zero",
    ],
)
@pytest.mark.parametrize("entry", ["materials", "ask"])
def test_an_invalid_depth_is_refused_before_any_build_retrieval_or_model_call(monkeypatch, limit, bad, entry):
    query, libraries, lightrag, model = make_query(max_hops=limit)
    builds = []

    def build(network_id):
        builds.append(network_id)
        raise AssertionError("the build must not be read for an invalid depth")

    monkeypatch.setattr(query, "_build", build)
    with pytest.raises(NetworkError) as raised:
        getattr(query, entry)(NETWORK_ID, QUESTION, max_hops=bad)
    assert raised.value.reason == "invalid-input"
    assert raised.value.detail == f"max_hops must be an integer from 0 to {limit}"
    assert builds == []
    assert (libraries.gets, lightrag.calls, model.calls) == (0, 0, 0)
