"""Fetching one public HTTP(S) resource for a source imported from a URL.

The fetch is one bounded GET: at most ``FETCH_DEADLINE`` seconds in all, at most ``max_bytes`` of
bytes, at most ``MAX_REDIRECTS`` redirects, and no credentials from the environment (``.netrc``,
proxy variables) or from the URL. Every failure is a ``Problem`` whose detail names the URL and the
reason; nothing here writes a library.
"""

import posixpath
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

import httpx

from lore_library.problems import Problem

FETCH_DEADLINE = 15  # seconds for one URL fetch, the connection and the whole body
FETCH_CHUNK = 64 * 1024  # bytes read from the response at a time
MAX_REDIRECTS = 5  # redirects followed for one URL
URL_LONGEST = 2048  # characters of one URL
USER_AGENT = "LoreLibrary/0.1"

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
    default) and ``max_bytes`` of body. A non-2xx response or a transport failure is 502
    ``source-unreachable``; a timeout is 504 ``source-fetch-timeout``; too many bytes is 413
    ``source-too-large``. The detail of each names the URL and the reason."""
    seconds = FETCH_DEADLINE if timeout is None else timeout
    deadline = time.monotonic() + seconds
    limits = httpx.Timeout(seconds)
    try:
        with httpx.Client(
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            timeout=limits,
            trust_env=False,  # no proxy variable or .netrc credential of the process
            headers={"User-Agent": USER_AGENT},
        ) as client:
            with client.stream("GET", url) as response:
                final_url = str(response.url)
                if not 200 <= response.status_code < 300:
                    raise Problem(
                        "source-unreachable",
                        detail=(
                            f"抓取 {url} 失败：HTTP {response.status_code} {response.reason_phrase}".rstrip()
                        ),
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
                    final_url=final_url,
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
