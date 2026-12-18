"""Offline HTTP snapshot contract. Deliberately has no network transport or storage."""

from datetime import datetime
from hashlib import sha256

import httpx
from snapshot_integrity import solve as finalize
from snapshot_response import solve as classify


def replay(url, fixture, *, requested, fetched_at, expected=None):
    """Run with an injected synthetic handler. Timestamp is fixture time, not publication time."""
    try:
        if requested is True and datetime.fromisoformat(fetched_at).tzinfo is not None:
            return _read(url, fixture, fetched_at, expected)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError):
        pass
    raise ValueError("snapshot-refused")


def _read(url, fixture, fetched_at, expected):
    target = httpx.URL(url)
    for hop in range(4):
        if (
            target.scheme != "https"
            or target.netloc != b"documents.invalid"
            or target.userinfo
            or target.fragment
            or target.query
        ):
            raise ValueError
        # New client for each hop: never forward cookies. Only the fixture can reply.
        with (
            httpx.Client(
                transport=httpx.MockTransport(fixture),
                trust_env=False,
                timeout=5,
                headers={"Accept-Encoding": "identity"},
            ) as client,
            client.stream("GET", target) as res,
        ):
            headers = res.headers
            length = headers.get("content-length")
            if length is not None and not (length.isascii() and length.isdigit() and len(length) <= 7):
                raise ValueError
            size = int(length) if length is not None else None
            locations = headers.get_list("location")
            result = classify(
                dict(
                    status=res.status_code,
                    media=headers.get("content-type", "").split(";")[0].strip().lower(),
                    encoding=headers.get("content-encoding", "").lower(),
                    length=size,
                    locations=locations,
                    hops=hop,
                )
            )
            if result is None:
                raise ValueError
            if result == "redirect":
                target = target.join(locations[0])
                continue
            data = bytearray()
            for chunk in res.iter_bytes():
                if len(data) + len(chunk) > 1048576:
                    raise ValueError
                data.extend(chunk)
            summary = finalize(
                dict(
                    kind=result,
                    size=len(data),
                    declared=size,
                    expected=expected,
                    observed=sha256(data).hexdigest(),
                    signature=data.startswith(b"%PDF-"),
                )
            )
            if not summary:
                raise ValueError
            return summary | dict(
                original_url=url, final_url=str(target), fetched_at=fetched_at, bytes=bytes(data)
            )
    raise ValueError
