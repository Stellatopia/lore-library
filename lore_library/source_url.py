"""Fetching one public HTTP(S) resource for a source imported from a URL.

The fetch is one bounded GET: at most ``FETCH_DEADLINE`` seconds in all, at most ``max_bytes`` of
bytes, at most ``MAX_REDIRECTS`` redirects, and no credentials from the environment (``.netrc``,
proxy variables) or from the URL. Before the URL and before every redirect hop, its host is
resolved and refused when any address is loopback, private, link-local (including the cloud
metadata address 169.254.169.254), unspecified, multicast or otherwise not globally routable. Each
request then connects only to the addresses just checked for that hop, without looking the host
name up again; TLS still uses the URL host name for SNI and certificate checks. Every failure is a
``Problem`` whose detail names the URL and the reason; nothing here writes a library.
"""

import inspect
import ipaddress
import posixpath
import socket
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

import httpcore
import httpx

from lore_library.problems import Problem

FETCH_DEADLINE = 15  # seconds for one URL fetch, the connection and the whole body
FETCH_CHUNK = 64 * 1024  # bytes read from the response at a time
MAX_REDIRECTS = 5  # redirects followed for one URL
URL_LONGEST = 2048  # characters of one URL
USER_AGENT = "LoreLibrary/0.1"
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
BLOCKED_URL = "不允许导入内网或本机地址的 URL"

# Content types a URL import may take; a text one is checked as UTF-8 text, a PDF as a PDF.
TEXT_MEDIA = {
    "application/json",
    "application/csv",
    "application/x-ndjson",
    "application/jsonl",
    "application/x-jsonlines",
}
BINARY_MEDIA = {"application/pdf", "application/octet-stream"}
CONTENT_SUFFIXES = {
    "text/markdown": ".md",
    "text/x-markdown": ".md",
    "text/plain": ".md",
    "text/csv": ".csv",
    "application/csv": ".csv",
    "application/x-ndjson": ".jsonl",
    "application/jsonl": ".jsonl",
    "application/x-jsonlines": ".jsonl",
    "application/json": ".jsonl",
    "application/pdf": ".pdf",
}


@dataclass(frozen=True)
class Fetched:
    """What one fetch returned: the addressed URL, the final URL after redirects, the bytes, the
    media type without parameters, and the time the fetch completed."""

    url: str
    final_url: str
    data: bytes
    content_type: str
    fetched_at: str


def validate_url(value):
    """``value`` as an http or https URL, stripped of surrounding whitespace. Anything else,
    including a URL with a user name or password, is 422 ``invalid-input`` with the reason."""
    if not isinstance(value, str):
        raise Problem("invalid-input", detail="URL 要一段文字")
    url = value.strip()
    if not 1 <= len(url) <= URL_LONGEST:
        raise Problem("invalid-input", detail=f"URL 要有 1 到 {URL_LONGEST} 个字符")
    if any(unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") or char.isspace() for char in url):
        raise Problem("invalid-input", detail="URL 不能含有空白或控制字符")
    try:
        parts = urlsplit(url)
        port = parts.port
        hostname = parts.hostname
    except ValueError:
        raise Problem("invalid-input", detail=f"URL 格式不对：{url}") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise Problem("invalid-input", detail=f"URL 只支持 http 和 https：{url}")
    if not hostname:
        raise Problem("invalid-input", detail=f"URL 缺少主机名：{url}")
    if parts.username is not None or parts.password is not None:
        raise Problem("invalid-input", detail="URL 不能带用户名或密码")
    if port is not None and not 1 <= port <= 65535:
        raise Problem("invalid-input", detail=f"URL 的端口超出范围：{url}")
    return url


# IPv6 forms that carry an IPv4 address or a transition prefix. They are refused as a whole
# rather than inspected, so an internal IPv4 wrapped inside one can never be treated as public.
EMBEDDED_IPV4_NETWORKS = (
    ipaddress.ip_network("::/96"),  # IPv4-compatible
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use NAT64
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated
)

# Special-purpose blocks that are not globally reachable yet are still reported as global by
# the standard library. Refused regardless of the address family.
NON_PUBLIC_NETWORKS = (
    ipaddress.ip_network("2001:20::/28"),  # ORCHIDv2
    ipaddress.ip_network("2001:30::/28"),  # DRI
    ipaddress.ip_network("192.88.99.0/24"),  # deprecated 6to4 relay anycast
)


def address_blocked(address):
    """Whether ``address`` is not certainly a public, globally routable one: loopback (127.0.0.0/8,
    ::1), private (RFC1918, ULA fc00::/7), link-local (169.254.0.0/16 incl. the cloud metadata
    address 169.254.169.254, fe80::/10), site-local (fec0::/10), unspecified, multicast, reserved,
    ORCHIDv2, DRI, the deprecated 6to4 relay anycast block, or any IPv4-carrying transition form
    (IPv4-mapped, IPv4-compatible, NAT64, IPv4-translated, 6to4, Teredo). Anything not certain to
    be public is refused."""
    if not address.is_global or address.is_multicast or address.is_reserved:
        return True
    if getattr(address, "ipv4_mapped", None) is not None:
        return True
    if getattr(address, "sixtofour", None) is not None or getattr(address, "teredo", None) is not None:
        return True
    if getattr(address, "is_site_local", False):
        return True
    if address.version == 6 and any(address in network for network in EMBEDDED_IPV4_NETWORKS):
        return True
    return any(address.version == network.version and address in network for network in NON_PUBLIC_NETWORKS)


def resolved_addresses(host, port):
    """Every address ``host`` names at ``port``, as ``ipaddress`` objects: an IP literal is
    itself; a name is looked up with ``getaddrinfo``. A failed lookup raises ``OSError``."""
    try:
        return [ipaddress.ip_address(host.split("%", 1)[0])]
    except ValueError:
        pass
    addresses = []
    for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        raw = info[4][0].split("%", 1)[0]
        try:
            addresses.append(ipaddress.ip_address(raw))
        except ValueError:
            raise socket.gaierror(f"无法解析地址 {raw}") from None
    return addresses


def check_host(url):
    """Refuse ``url`` before it is fetched when its host is or resolves to any blocked address
    (``address_blocked``). A lookup is made for every hop, so DNS answers are checked again on
    every redirect. An unresolvable host is 502 ``source-unreachable``; a blocked one is 422
    ``invalid-input`` with the message ``BLOCKED_URL`` and the URL. Returns the checked
    addresses so the request can be pinned to exactly them."""
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise Problem("invalid-input", detail=f"{BLOCKED_URL}：{url}")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        addresses = resolved_addresses(host, port)
    except (OSError, UnicodeError) as error:
        reason = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
        raise Problem(
            "source-unreachable", detail=f"抓取 {url} 失败：无法解析主机 {host}（{reason}）"
        ) from None
    if not addresses or any(address_blocked(address) for address in addresses):
        raise Problem("invalid-input", detail=f"{BLOCKED_URL}：{url}")
    return addresses


class _PinnedBackend(httpcore.NetworkBackend):
    """Connects only to the addresses checked for one hop, in order, without looking the host
    name up again. The handshake name remains the URL host: httpcore passes ``host`` here only to
    name the target and separately passes the origin host to ``start_tls``."""

    def __init__(self, host, port, addresses, deadline):
        self._host = _host_key(host)
        self._port = port
        self._addresses = tuple(addresses)
        self._deadline = deadline

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if _host_key(host) != self._host or port != self._port or local_address is not None:
            raise httpcore.ConnectError(f"拒绝连接到未检查的目标 {host}:{port}")
        if not self._addresses:
            raise httpcore.ConnectError("没有已检查的地址可连接")
        failures = []
        all_timeouts = True
        backend = httpcore.SyncBackend()
        for address in self._addresses:
            if not isinstance(address, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
                failures.append(f"{address!r}: 不是 IP 地址")
                all_timeouts = False
                continue
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                failures.append(f"{address}: timed out")
                continue
            slot = remaining if timeout is None else min(timeout, remaining)
            try:
                return backend.connect_tcp(
                    str(address),
                    port,
                    timeout=slot,
                    local_address=None,
                    socket_options=socket_options,
                )
            except httpcore.ConnectTimeout:
                failures.append(f"{address}: timed out")
            except httpcore.ConnectError as error:
                failures.append(f"{address}: {error}")
                all_timeouts = False
        reason = "；".join(failures) or "没有可用地址"
        if all_timeouts:
            raise httpcore.ConnectTimeout(reason)
        raise httpcore.ConnectError(reason)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("不允许 Unix 套接字连接")

    def sleep(self, seconds):
        time.sleep(seconds)


def _host_key(host):
    """The form of a host name httpcore uses for the connection origin (ASCII IDNA, no final dot)."""
    name = host.rstrip(".").lower()
    try:
        return name.encode("idna").decode("ascii")
    except UnicodeError:
        return name


def _pinned_transport(host, port, addresses, url, deadline):
    """An httpx transport whose pool uses ``_PinnedBackend`` for exactly this hop, sharing the
    fetch's absolute ``deadline`` (``time.monotonic()``) across every address it tries.

    httpx 0.29.0 does not pass a network backend through ``HTTPTransport``, so this replaces the
    private ``_pool._network_backend`` of a fresh transport after checking its shape: ``_pool``
    must be a plain ``httpcore.ConnectionPool`` (httpcore 1.0.9), whose constructor accepts
    ``network_backend`` and whose default backend is ``SyncBackend``. Any different shape is
    refused instead of falling back to a lookup by host name.
    """
    transport = None
    try:
        transport = httpx.HTTPTransport(trust_env=False)
        pool = getattr(transport, "_pool", None)
        parameters = inspect.signature(httpcore.ConnectionPool).parameters
        if (
            type(pool) is not httpcore.ConnectionPool
            or "network_backend" not in parameters
            or not isinstance(getattr(pool, "_network_backend", None), httpcore.SyncBackend)
        ):
            raise RuntimeError("当前 httpx/httpcore 没有可替换的连接后端")
        backend = _PinnedBackend(host, port, addresses, deadline)
        pool._network_backend = backend
        if getattr(pool, "_network_backend", None) is not backend:
            raise RuntimeError("连接后端设置后未生效")
    except Exception as error:
        if transport is not None:
            try:
                transport.close()
            except Exception:  # noqa: BLE001 - closing a failed setup must not hide the reason
                pass
        reason = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
        raise Problem(
            "source-unreachable", detail=f"抓取 {url} 失败：无法固定已检查的连接地址（{reason}）"
        ) from None
    return transport


def media_supported(media):
    """Whether ``media`` (a media type without parameters) can be a source: text, PDF, JSON as
    JSONL, or an unnamed/octet-stream body whose bytes still have to pass the format checks."""
    return media == "" or media.startswith("text/") or media in TEXT_MEDIA or media in BINARY_MEDIA


def filename_for(final_url, given, media):
    """The name the source keeps: ``given`` when it was given; else the last segment of the URL
    path when it has an extension; else that segment or the host with the extension ``media``
    names, Markdown when it names none. The name is only made up here: ``validate_name`` and the
    format checks in the caller still refuse it."""
    if given is not None:
        return given
    parts = urlsplit(final_url)
    base = safe_name(unquote(posixpath.basename(parts.path)))
    stem, suffix = posixpath.splitext(base)
    if suffix and stem and stem != ".":
        return base if len(base) <= 255 else f"{base[: 255 - len(suffix)]}{suffix}"
    stem = safe_name(base.strip("."))
    if not stem or stem in (".", ".."):
        stem = safe_name((parts.hostname or "index").replace(":", "-")) or "index"
    suffix = CONTENT_SUFFIXES.get(media, ".md")
    return f"{stem[: 255 - len(suffix)]}{suffix}"


def safe_name(value):
    """A file name segment that cannot leave its directory or hold a control character: path
    separators and control/separator characters become ``-``."""
    cleaned = "".join(
        "-" if char in "/\\" or unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") else char
        for char in value
    )
    return cleaned.strip()


def fetched_at_now():
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fetch(url, *, max_bytes, timeout=None):
    """The response of one GET of ``url`` within ``timeout`` seconds (``FETCH_DEADLINE`` by
    default) and ``max_bytes`` of body. The host of ``url`` and of every redirect target is
    checked with ``check_host`` before that hop is requested, and the connection is pinned to the
    addresses just checked. A non-2xx response or a transport failure is 502
    ``source-unreachable``; a timeout is 504 ``source-fetch-timeout``; too many bytes is 413
    ``source-too-large``; a blocked host is 422 ``invalid-input``. The detail of each names the URL
    and the reason."""
    seconds = FETCH_DEADLINE if timeout is None else timeout
    deadline = time.monotonic() + seconds
    limits = httpx.Timeout(seconds)
    current = validate_url(url)
    followed = 0
    try:
        while True:
            addresses = check_host(current)
            parts = urlsplit(current)
            host = parts.hostname or ""
            port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
            transport = _pinned_transport(host, port, addresses, url, deadline)
            with httpx.Client(
                transport=transport,
                follow_redirects=False,
                timeout=limits,
                trust_env=False,  # no proxy variable or .netrc credential of the process
                headers={"User-Agent": USER_AGENT},
            ) as client:
                with client.stream("GET", current) as response:
                    status = response.status_code
                    location = response.headers.get("location")
                    if status in REDIRECT_STATUSES and location:
                        if followed >= MAX_REDIRECTS:
                            raise Problem(
                                "source-unreachable",
                                detail=f"抓取 {url} 失败：重定向超过 {MAX_REDIRECTS} 次",
                            )
                        current = redirect_target(url, response, location)
                        followed += 1
                        continue
                    if not 200 <= status < 300:
                        raise Problem(
                            "source-unreachable",
                            detail=(f"抓取 {url} 失败：HTTP {status} {response.reason_phrase}".rstrip()),
                        )
                    declared = response.headers.get("content-length")
                    if declared and declared.strip().isdigit() and int(declared) > max_bytes:
                        raise Problem("source-too-large", detail=too_large(url, int(declared), max_bytes))
                    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    chunks = bytearray()
                    for chunk in response.iter_bytes(chunk_size=FETCH_CHUNK):
                        if time.monotonic() > deadline:
                            raise timeout_problem(url, seconds)
                        chunks.extend(chunk)
                        if len(chunks) > max_bytes:
                            raise Problem("source-too-large", detail=too_large(url, len(chunks), max_bytes))
                    return Fetched(
                        url=url,
                        final_url=str(response.url),
                        data=bytes(chunks),
                        content_type=media,
                        fetched_at=fetched_at_now(),
                    )
    except Problem:
        raise
    except httpx.TimeoutException as error:
        raise timeout_problem(url, seconds, error) from None
    except httpx.TooManyRedirects:
        raise Problem(
            "source-unreachable",
            detail=f"抓取 {url} 失败：重定向超过 {MAX_REDIRECTS} 次",
        ) from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
        reason = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
        raise Problem("source-unreachable", detail=f"抓取 {url} 失败：{reason}") from None


def redirect_target(url, response, location):
    """The absolute http(s) URL ``location`` of one redirect answers, validated the way the
    imported URL was; a target that is not a plain http(s) URL is 502 ``source-unreachable``."""
    try:
        return validate_url(str(response.url.join(location)))
    except Problem as error:
        raise Problem(
            "source-unreachable",
            detail=f"抓取 {url} 失败：重定向地址无效（{error.detail}）",
        ) from None
    except (httpx.InvalidURL, ValueError) as error:
        reason = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
        raise Problem(
            "source-unreachable",
            detail=f"抓取 {url} 失败：重定向地址无效（{reason}）",
        ) from None


def timeout_problem(url, seconds, error=None):
    """The 504 of one fetch that did not finish within ``seconds``."""
    if error is None:
        reason = "没在时限内完成"
    elif str(error):
        reason = f"{type(error).__name__}: {error}"
    else:
        reason = type(error).__name__
    return Problem("source-fetch-timeout", detail=f"抓取 {url} 超时（{seconds:g} 秒）：{reason}")


def too_large(url, size, limit):
    return f"抓取 {url} 的内容有 {size} 字节，超过上限 {limit} 字节"
