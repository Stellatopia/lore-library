"""Regress the user's current lookup. Never pass an out-of-period value to a chooser."""

from uuid import uuid4

import current_evidence as ce
import pytest

LID, SID = str(uuid4()), str(uuid4())
ROOT = f"/v1/libraries/{LID}"
REF = dict(source_id=SID, content_sha256="6" * 64, version=1, start_line=1, end_line=1)


def reader(start, end, **change):
    def fetch(route, data=None, text=False):
        if route == ROOT + "/sources/resolve":
            return dict(
                REF,
                status="resolved",
                library_id=LID,
                content_hash_verified=True,
                filename="facts.md",
                text="K38 allocation 81",
            )
        assert route == ROOT + f"/sources/{SID}/provenance"
        return (
            dict(
                source_id=SID,
                sha256=REF["content_sha256"],
                valid_from=start,
                valid_until=end,
                published_at=None,
            )
            | change
        )

    return fetch


@pytest.mark.parametrize(
    "start,end,ok",
    [
        (None, None, True),
        ("2099-01-01", None, False),
        (None, "2024-08-01", False),
        ("2024-08-01", "2024-08-02", True),
        ("2024-08-01", "2024-08-01", False),
        ("bad", None, False),
    ],
)
def test_active_period(start, end, ok):
    req = ce.dated(reader(start, end), "2024-08-01")
    result = req(ROOT + "/sources/resolve", {"source_ref": REF})
    assert ("text" in result) == ok


def test_recheck_on_day_change(monkeypatch):
    monkeypatch.setattr(ce, "today", lambda: "2026-12-18")
    req = ce.dated(reader(None, "2026-12-19"))
    assert req(ROOT + "/sources/resolve", {"source_ref": REF})["text"]
    monkeypatch.setattr(ce, "today", lambda: "2026-12-19")
    assert "text" not in req(ROOT + "/sources/resolve", {"source_ref": REF})


@pytest.mark.parametrize("change", [{"source_id": str(uuid4())}, {"sha256": "b" * 64}])
def test_mismatched_authority(change):
    req = ce.dated(reader(None, None, **change))
    assert "text" not in req(ROOT + "/sources/resolve", {"source_ref": REF})


@pytest.mark.parametrize("provision", ["agent", "direct"])
def test_undated_http_shape_and_broken_declaration(provision):
    standard = reader(None, None)
    record = {
        "source_id": SID,
        "sha256": REF["content_sha256"],
        "published_at": None,
        "ingested_at": "2026-12-18T15:33:30.437631Z",
        "verification": "unknown",
        "provision": provision,
    }

    def api(route, *args):
        if route.endswith("/provenance"):
            return record
        return standard(route, *args)

    dated_request = ce.dated(api)
    assert dated_request(ROOT + "/sources/resolve", {"source_ref": REF})["text"]
    record["valid_from"] = "2099-01-01"
    assert "text" not in dated_request(ROOT + "/sources/resolve", {"source_ref": REF})
