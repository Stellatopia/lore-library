"""Resolving page links for the browser scenario uses the configured target host."""

from __future__ import annotations

import pytest

from e2e.support import IsolationError, resolve_link, validate_base_url

BASE_URL = "http://127.0.0.1:8765"


def test_a_relative_link_uses_the_configured_host():
    href = "/page/libraries/lib-1/view?path=raw/articles/a.md&start=2&end=3#L7"

    resolved = resolve_link(BASE_URL, href)

    assert resolved == f"{BASE_URL}{href}"


def test_a_link_cannot_be_resolved_without_a_configured_host():
    with pytest.raises(IsolationError, match="LORE_E2E_BASE_URL"):
        resolve_link("", "/page/libraries/lib-1/view")


def test_an_unset_target_address_is_refused_before_use():
    with pytest.raises(IsolationError, match="LORE_E2E_BASE_URL"):
        validate_base_url("")
