"""Filter verified originals by declared applicability before exposing text to a consumer."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from evidence import dates_on
from membership import day
from query import QueryError


def today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def active(read, lid, ref, as_of=None):
    sid = ref["source_id"]
    if str(UUID(sid)) != sid or str(UUID(lid)) != lid:
        return False
    try:
        record = read(f"/v1/libraries/{lid}/sources/{sid}/provenance")
    except QueryError as exc:
        if exc.status in (403, 404, 410):
            return False
        raise
    # Undeclared sources use the exact short receipt returned by sources.provenance.
    # A partially missing declaration must never be interpreted as open-ended.
    if (
        isinstance(record, dict)
        and set(record) == {"source_id", "sha256", "published_at", "ingested_at", "verification", "provision"}
        and record["verification"] == "unknown"
        and record["published_at"] is None
        and record["provision"] in ("agent", "direct", "unknown")
        and isinstance(record["ingested_at"], str)
    ):
        record = dict(record, valid_from=None, valid_until=None)
    if (
        not isinstance(record, dict)
        or record.get("source_id") != sid
        or record.get("sha256") != ref["content_sha256"]
        or not {"valid_from", "valid_until", "published_at"} <= record.keys()
    ):
        return False
    bounds = {
        "valid_from": record["valid_from"],
        "valid_until": record["valid_until"],
        "published": record["published_at"],
    }
    return dates_on(bounds, as_of if as_of is not None else today()) is not None


def dated(read, as_of=None):
    if as_of is not None:
        day(as_of)

    def request(path, data=None, text=False):
        reply = read(path, data, text)
        if (
            path.endswith("/sources/resolve")
            and isinstance(reply, dict)
            and reply.get("status") == "resolved"
        ):
            lid = path.split("/")[3]
            ref = data["source_ref"]
            if reply.get("library_id") != lid or not active(read, lid, ref, as_of):
                return {"status": "unavailable"}
        return reply

    return request
