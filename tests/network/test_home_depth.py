"""The Thinking Effort to retrieval-hops conversion of the home dialog (issue #420).

Pure input parsing: no service, port, database or model is used. The tiers are Minimal (0),
Low (1), Medium (2) and High (3), with Low as the default; the returned hops are the
smaller of the tier and the service limit. The service limit is the already validated
non-negative integer, and an unknown tier is refused with an input error.
"""

from __future__ import annotations

import pytest

from lore_library.page import home_scope

TIERS = (("Minimal", 0), ("Low", 1), ("Medium", 2), ("High", 3))


@pytest.mark.parametrize(("effort", "hops"), [*TIERS, (None, 1)])
def test_hops_for_effort_maps_the_four_tiers_and_the_default_when_three_hops_are_allowed(effort, hops):
    assert home_scope.hops_for_effort(effort, 3) == hops


def test_hops_for_effort_gives_the_tiers_in_order_zero_to_three():
    assert [home_scope.hops_for_effort(effort, 3) for effort, _hops in TIERS] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    ("effort", "hops"),
    [
        ("minimal", 0),
        ("LOW", 1),
        ("Medium", 2),
        ("HIGH", 3),
        (" minimal ", 0),
        ("\tLow\n", 1),
        ("  medium  ", 2),
        ("\nHigh\t", 3),
    ],
)
def test_hops_for_effort_ignores_case_and_surrounding_whitespace(effort, hops):
    assert home_scope.hops_for_effort(effort, 3) == hops


@pytest.mark.parametrize(
    ("effort", "max_hops", "hops"),
    [
        ("Minimal", 1, 0),
        ("Low", 1, 1),
        ("Medium", 1, 1),
        ("High", 1, 1),
        (None, 1, 1),
        ("Minimal", 0, 0),
        ("Low", 0, 0),
        ("Medium", 0, 0),
        ("High", 0, 0),
        (None, 0, 0),
        ("Minimal", 3, 0),
        ("Low", 3, 1),
        ("Medium", 3, 2),
        ("High", 3, 3),
        ("High", 7, 3),
        ("Medium", 2, 2),
        ("Low", 4, 1),
    ],
)
def test_hops_for_effort_returns_the_smaller_of_the_tier_and_the_service_limit(effort, max_hops, hops):
    assert home_scope.hops_for_effort(effort, max_hops) == hops


@pytest.mark.parametrize(
    "effort",
    ["Extreme", "none", "", "   ", "low high", "low,high", 0, 2, 3, True, ["Low"]],
)
def test_hops_for_effort_refuses_an_unknown_tier_instead_of_treating_it_as_high(effort):
    with pytest.raises(home_scope.ScopeError) as raised:
        home_scope.hops_for_effort(effort, 3)
    assert raised.value.kind == "effort-invalid"
    assert "Minimal、Low、Medium、High" in raised.value.detail
