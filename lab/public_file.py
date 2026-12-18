"""One explicit, anonymous public URL. No browser, proxies, cookies or follow-up actions."""

import ipaddress
import signal
import socket
from datetime import UTC, datetime
from hashlib import sha256
from time import monotonic

import httpx
from snapshot_integrity import solve as integrity
from snapshot_media import solve as media
from snapshot_response import solve as classify


def public(url, resolve):
    host = url.raw_host.decode()
    if (
        url.scheme not in ("http", "https")
        or url.port is not None
        or not host
        or url.userinfo
        or b"@" in url.netloc
        or url.fragment
        or url.query
        or "%" in host
        or host.endswith(".")
        or len(str(url)) > 2048
    ):
        raise ValueError("use a public URL without credentials, query or fragment")
    destinations = resolve(host, 443 if url.scheme == "https" else 80, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(row[4][0]) for row in destinations]
    for address in addresses:
        if (
            not address.is_global
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
            or address.is_loopback
            or address.is_link_local
            or str(address) == "168.63.129.16"
            or (
                address.version == 6
                and (
                    address.ipv4_mapped
                    or address.sixtofour
                    or address.teredo
                    or address.is_site_local
                    or address in ipaddress.ip_network("64:ff9b::/96")
                )
            )
        ):
            raise ValueError("nonpublic address")
    if not addresses:
        raise ValueError("unknown host")
    return str(min(addresses, key=lambda a: a.version))


def read(url, *, resolve=socket.getaddrinfo, transport=None):
    # The actual connection is made to an already validated address. Use the
    # original host for SNI, certificate validation and HTTP virtual hosting.
    if len(url) > 2048 or "\\" in url or any(ord(c) <= 32 for c in url):
        raise ValueError("invalid URL")
    original = target = httpx.URL(url)
    seen = set()
    end = monotonic() + 15
    for hop in range(4):
        if target in seen or (original.scheme == "https" and target.scheme != "https"):
            raise ValueError("unsafe redirect")
        seen.add(target)
        ip = public(target, resolve)
        remaining = end - monotonic()
        if remaining <= 0:
            raise TimeoutError
        with httpx.Client(transport=transport, trust_env=False, timeout=min(5, remaining)) as client:
            with client.stream(
                "GET",
                target.copy_with(host=ip),
                headers={"Host": target.raw_host.decode(), "Accept-Encoding": "identity"},
                extensions={"sni_hostname": target.raw_host.decode()},
            ) as reply:
                h = reply.headers
                length = h.get("content-length")
                if length is not None and not (length.isascii() and length.isdigit() and len(length) < 8):
                    raise ValueError("invalid size")
                n = int(length) if length else None
                links = h.get_list("location")
                kind = classify(
                    dict(
                        status=reply.status_code,
                        media=h.get("content-type", "").split(";")[0].strip().lower(),
                        encoding=h.get("content-encoding", "").lower(),
                        length=n,
                        locations=links,
                        hops=hop,
                    )
                )
                if kind == "redirect":
                    target = target.join(links[0])
                    continue
                if not kind or media(h.get_list("content-type")) != kind:
                    raise ValueError("response refused")
                data = bytearray()
                for chunk in reply.iter_bytes():
                    if len(data) + len(chunk) > 1048576 or monotonic() > end:
                        raise ValueError("size or time limit")
                    data.extend(chunk)
                summary = integrity(
                    dict(
                        kind=kind,
                        size=len(data),
                        declared=n,
                        expected=None,
                        observed=sha256(data).hexdigest(),
                        signature=data.startswith(b"%PDF-"),
                    )
                )
                if not summary:
                    raise ValueError("invalid body")
                if kind != "pdf":
                    data.decode()
                return summary | dict(
                    original_url=str(original),
                    final_url=str(target),
                    fetched_at=datetime.now(UTC).isoformat(),
                ), bytes(data)
    raise ValueError("redirect limit")


def fetch(lib, url):
    """Store inert bytes separately. Parsing and publishing require an explicit document command."""

    def deadline(*_):
        raise TimeoutError

    old = signal.signal(signal.SIGALRM, deadline)
    try:
        signal.alarm(15)
        meta, body = read(url)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    import json

    folder = lib.opts.home / "snapshots" / meta["sha256"]
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / ("snapshot." + meta["extension"])
    if not target.exists():
        with target.open("xb") as output:
            output.write(body)
    if target.read_bytes() != body:
        raise ValueError("snapshot integrity")
    record = folder / (sha256(json.dumps(meta).encode()).hexdigest() + ".json")
    record.write_text(json.dumps(meta))
    return meta | {"path": str(target), "receipt": str(record)}
