"""Fixtures of the local-only browser scenario: gate, no-cookie reader and Chromium page."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from e2e.support import (
    BASE_URL_ENV,
    STEP_TIMEOUT_S,
    IsolationError,
    confirm_target,
    make_verifier,
    skip_reason,
    validate_base_url,
)


@dataclass
class BrowserSession:
    """One Chromium page with its trace, and local-temp screenshots on failure."""

    page: object
    context: object
    artifacts: str | None = None
    _trace_stopped: bool = False

    def save_failure_artifacts(self, ledger_report):
        """Write the screenshot, the trace and the step report below the local temp directory."""
        directory = Path(tempfile.mkdtemp(prefix="lore-e2e-"))
        (directory / "steps.txt").write_text(ledger_report + "\n", encoding="utf-8")
        try:
            self.page.screenshot(path=str(directory / "failure.png"), full_page=True)
        except Exception as error:  # noqa: BLE001 - an artifact failure must not hide the finding
            (directory / "screenshot-error.txt").write_text(str(error), encoding="utf-8")
        try:
            if not self._trace_stopped:
                self.context.tracing.stop(path=str(directory / "trace.zip"))
                self._trace_stopped = True
        except Exception as error:  # noqa: BLE001
            (directory / "trace-error.txt").write_text(str(error), encoding="utf-8")
        self.artifacts = str(directory)
        return self.artifacts

    def finish(self):
        """Discard the trace on success."""
        if not self._trace_stopped:
            try:
                self.context.tracing.stop()
            finally:
                self._trace_stopped = True


@pytest.fixture(scope="session")
def target(request):
    """The gate, loopback address and isolation of the service, checked before any write."""
    reason = skip_reason()
    if reason is not None:
        pytest.skip(reason)
    if hasattr(request.config, "workerinput"):
        pytest.fail("真实页面测试只允许串行执行，请传 -n 0")
    try:
        base_url = validate_base_url(os.environ.get(BASE_URL_ENV, ""))
    except IsolationError as error:
        pytest.fail(f"写操作前确认目标地址失败，未执行任何写操作：{error}")
    verifier = make_verifier(base_url)
    try:
        try:
            confirmed = confirm_target(base_url, verifier, os.environ)
        except IsolationError as error:
            pytest.fail(f"写操作前确认隔离条件失败，未执行任何写操作：{error}")
        yield confirmed
    finally:
        verifier.close()


@pytest.fixture
def session(target):
    """A fresh headless Chromium page; launched only after the target is confirmed."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context()
        context.tracing.start(screenshots=True, snapshots=True, sources=False)
        page = context.new_page()
        timeout_ms = STEP_TIMEOUT_S * 1000
        page.set_default_timeout(timeout_ms)
        page.set_default_navigation_timeout(timeout_ms)
        session = BrowserSession(page=page, context=context)
        try:
            yield session
        finally:
            try:
                session.finish()
            finally:
                context.close()
                browser.close()
