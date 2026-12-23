"""Gates, the no-cookie verification client and step bookkeeping of the browser scenario.

The scenario follows the pages of the service. This module only holds the checks outside the
browser: the environment gate, the isolation check run before any write, read-only HTTP reads of
the same service without a cookie, and the record of which step failed first.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

LIVE_ENV = "LORE_E2E_LIVE"
BASE_URL_ENV = "LORE_E2E_BASE_URL"
COMPILE_TIMEOUT_ENV = "LORE_E2E_COMPILE_TIMEOUT_S"
ASK_TIMEOUT_ENV = "LORE_E2E_ASK_TIMEOUT_S"
STEP_TIMEOUT_S = 30
DEFAULT_COMPILE_TIMEOUT_S = 600
DEFAULT_ASK_TIMEOUT_S = 300

FILES_STORAGE_TITLE = "LoreLibrary on-disk library API"
STEPS = (
    "1. 建库",
    "2. 上传并打开来源",
    "3. 编译",
    "4. 打开文章",
    "5. 检索",
    "6. 提问",
    "7. 点出处",
)

SOURCE_FILE = Path(__file__).resolve().parent / "fixtures" / "zheron252q-stock.md"
SEARCH_WORD = "zheron252q"
QUESTION = "zheron252q 的库存是多少罐？"
EXPECTED_STOCK = "37"
EXPECTED_UNIT = "罐"


class IsolationError(RuntimeError):
    """The target or isolation condition could not be confirmed before any write."""


def skip_reason(environ=None):
    """Why the scenario does not run, or None when ``LORE_E2E_LIVE`` is on."""
    environ = os.environ if environ is None else environ
    if environ.get(LIVE_ENV) != "1":
        return (
            f"未设置 {LIVE_ENV}=1：这条场景只在本机真实服务、真实模型和浏览器上真跑，"
            "普通测试和 CI 默认跳过；见 e2e/README.md"
        )
    return None


def validate_base_url(raw):
    """The normalized ``http://127.0.0.1:<port>`` address, or ``IsolationError``."""
    if not raw:
        raise IsolationError(f"{LIVE_ENV}=1，但 {BASE_URL_ENV} 没有设置")
    try:
        parts = urlsplit(raw.strip())
        port = parts.port
    except ValueError as error:
        raise IsolationError(f"{BASE_URL_ENV} 不是合法的地址：{raw!r}（{error}）") from None
    if parts.scheme not in ("http", "https"):
        raise IsolationError(f"{BASE_URL_ENV} 必须是 http(s) 地址：{raw!r}")
    if parts.username is not None or parts.password is not None:
        raise IsolationError(f"{BASE_URL_ENV} 不能带用户名或密钥：{raw!r}")
    if parts.hostname != "127.0.0.1":
        raise IsolationError(f"{BASE_URL_ENV} 必须指向 127.0.0.1，实际是 {parts.hostname!r}")
    if port is None:
        raise IsolationError(f"{BASE_URL_ENV} 必须写清端口：{raw!r}")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise IsolationError(f"{BASE_URL_ENV} 只能指向服务根地址：{raw!r}")
    return f"{parts.scheme}://127.0.0.1:{port}"


def resolve_link(base_url, href):
    """Resolve a page link against the configured service address.

    The host comes only from ``base_url``; without it the link is refused with the reason
    instead of falling back to a placeholder host.
    """
    if not base_url:
        raise IsolationError(f"解析相对链接需要 {BASE_URL_ENV} 配置的目标地址，不能使用占位 host")
    return urljoin(base_url, href)


def timeout_seconds(environ, name, default):
    """One positive whole number of seconds from the environment, or the default."""
    raw = environ.get(name)
    if raw is None or raw == "":
        return default
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) <= 0:
        raise IsolationError(f"{name} 必须是正整数秒，实际是 {raw!r}")
    return int(raw)


@dataclass(frozen=True)
class LiveTarget:
    """One confirmed loopback service and its separate no-cookie reader."""

    base_url: str
    compile_timeout_s: int
    ask_timeout_s: int
    verifier: Verifier


class Verifier:
    """Reads the backend of the same service without the browser's cookies or storage."""

    def __init__(self, base_url):
        self.base_url = base_url
        self.client = httpx.Client(
            base_url=base_url,
            cookies=httpx.Cookies(),
            trust_env=False,
            timeout=httpx.Timeout(30.0),
        )

    def close(self):
        self.client.close()

    def get(self, path, *, params=None, expected=200):
        """GET ``path`` without a cookie; assert the expected status."""
        assert not self.client.cookies, "验证客户端不应持有 Cookie"
        response = self.client.get(path, params=params, headers={"Accept": "application/json"})
        self.client.cookies.clear()
        assert response.status_code == expected, (
            f"后端读取 {path} 期望 {expected}，实际 {response.status_code}：{response.text[:500]}"
        )
        return response

    def get_json(self, path, *, params=None, expected=200):
        return self.get(path, params=params, expected=expected).json()

    def get_text(self, path, *, params=None, expected=200):
        return self.get(path, params=params, expected=expected).text

    def run(self, run_id):
        """The processing record written by this service for ``run_id``."""
        return self.get_json(f"/v1/runs/{run_id}")

    def source_lines(self, library_id, source_id, start_line, end_line):
        """The body lines of a source as the read-back API reports them."""
        return self.get_json(
            f"/v1/libraries/{library_id}/sources/{source_id}/content",
            params={"start_line": start_line, "end_line": end_line},
        )


def make_verifier(base_url):
    return Verifier(base_url)


def confirm_target(base_url, verifier, environ):
    """Confirm the service and isolation before any page writes.

    The target is the ``files`` storage contract, the page answers, the root holds no library at
    all, and both timeout settings are usable. Anything else stops before the first write.
    """
    try:
        document = verifier.get_json("/openapi.json")
        title = document.get("info", {}).get("title")
        if title != FILES_STORAGE_TITLE:
            raise IsolationError(
                f"目标服务不是 files 存储的契约（info.title 是 {title!r}，期望 {FILES_STORAGE_TITLE!r}）"
            )
        page = verifier.get_text("/page/libraries")
        if "知识库" not in page or "还没有库。" not in page:
            raise IsolationError("目标服务的库列表不是空库页面")
        listing = verifier.get_json("/v1/libraries", params={"status": "all", "limit": 100})
        if listing.get("items") or listing.get("next_offset") is not None:
            raise IsolationError(
                "隔离条件不满足：目标服务已有库 "
                f"{[item.get('name') for item in listing.get('items') or []]}；请起一个空根目录的新服务"
            )
        compile_timeout_s = timeout_seconds(environ, COMPILE_TIMEOUT_ENV, DEFAULT_COMPILE_TIMEOUT_S)
        ask_timeout_s = timeout_seconds(environ, ASK_TIMEOUT_ENV, DEFAULT_ASK_TIMEOUT_S)
    except IsolationError:
        raise
    except (httpx.HTTPError, AssertionError, ValueError) as error:
        raise IsolationError(f"目标服务不可用或响应不符：{error}") from error
    return LiveTarget(base_url, compile_timeout_s, ask_timeout_s, verifier)


class StepLedger:
    """The seven steps: which passed, which failed first, and which were not reached."""

    def __init__(self, steps):
        self.steps = tuple(steps)
        self.state = {step: "未到达" for step in self.steps}
        self.failed = None

    @contextmanager
    def step(self, name):
        self.state[name] = "进行中"
        try:
            yield
        except BaseException:
            self.state[name] = "失败"
            if self.failed is None:
                self.failed = name
            raise
        else:
            self.state[name] = "通过"

    def report(self):
        lines = [f"第一个失败点：{self.failed or '无'}"]
        lines.extend(f"  {name}：{self.state[name]}" for name in self.steps)
        return "\n".join(lines)


def count_body_lines(text):
    """Lines of an upload body as the service counts them: LF ends a line, a trailing LF none."""
    lines = text.split("\n")
    if text.endswith("\n"):
        lines = lines[:-1]
    return len(lines)


def body_lines(text):
    lines = text.split("\n")
    return lines[:-1] if text.endswith("\n") else lines


def library_id_from_url(url):
    """The library UUID in the path of a library page."""
    path = urlsplit(url).path
    match = re.fullmatch(r"/page/libraries/([0-9a-fA-F-]{36})", path)
    if match is None:
        raise AssertionError(f"当前页面不是库页：{url}")
    return match.group(1)


def query_of(url):
    """The query parameters of a URL as ``{name: [values]}``."""
    return parse_qs(urlsplit(url).query)


def run_id_in_page(page):
    """The processing-record id shown on a result page."""
    text = page.locator(".run-id").inner_text()
    match = re.search(r"处理记录：([0-9a-fA-F-]{36})", text)
    if match is None:
        raise AssertionError(f"结果页没有显示处理记录编号：{text!r}")
    return match.group(1)
