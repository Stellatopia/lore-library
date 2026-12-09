"""F17-T02 (LIB-03/05): filters, stable order, bounded pagination, continuation."""

from datetime import UTC, datetime

from conftest import PREFIX, assert_page


def _walk(libraries, status="active", limit=7):
    items, offset, pages = [], None, 0
    while True:
        params = {"status": status, "limit": limit}
        if offset is not None:
            params["offset"] = offset
        r = libraries.c.get("/v1/libraries", params=params)
        assert r.status_code == 200, r.text
        page = r.json()
        assert_page(page, limit, offset or 0)
        items.extend(page["items"])
        offset = page["next_offset"]
        pages += 1
        assert pages < 10000
        if offset is None:
            return items, pages


def test_filters_and_order_match_database(libraries):
    active = [libraries.seed(PREFIX + f"active-{i}") for i in range(5)]
    archived = [libraries.seed(PREFIX + f"archived-{i}", status="archived") for i in range(2)]
    # Tied creation timestamps: order must then fall back to the identifier.
    tie = datetime(2026, 1, 1, tzinfo=UTC)
    tied = sorted(libraries.seed(PREFIX + "tied", created_at=tie) for _ in range(3))
    for library_id in tied:
        libraries.conn.execute(
            "UPDATE library SET created_at = %s, updated_at = %s WHERE id = %s",
            (tie, tie, library_id),
        )

    rows = libraries.rows()  # ORDER BY created_at, id on a separate connection
    default, _ = _walk(libraries)
    archived_items, _ = _walk(libraries, "archived")
    everything, _ = _walk(libraries, "all")
    ids = {
        "active": [item["id"] for item in default],
        "archived": [item["id"] for item in archived_items],
        "all": [item["id"] for item in everything],
    }
    assert ids["active"] == [row[0] for row in rows if row[3] == "active"]
    assert ids["archived"] == [row[0] for row in rows if row[3] == "archived"]
    assert ids["all"] == [row[0] for row in rows]
    assert set(active + tied) <= set(ids["active"]) and not set(archived) & set(ids["active"])
    assert set(archived) <= set(ids["archived"])
    assert set(active + archived + tied) <= set(ids["all"])
    assert [i for i in ids["all"] if i in tied] == tied
    # Listing and GET agree for an archived library, which the default listing excludes.
    got = libraries.c.get(f"/v1/libraries/{archived[0]}")
    assert got.status_code == 200 and got.json()["status"] == "archived"


def test_default_limit_and_continuation(libraries):
    for i in range(51):
        libraries.seed(PREFIX + f"default-page-{i}")
    expected_ids = [row[0] for row in libraries.rows() if row[3] == "active"]
    assert len(expected_ids) > 50
    first = libraries.c.get("/v1/libraries")
    assert first.status_code == 200, first.text
    page = first.json()
    assert_page(page, 50, 0)
    assert [item["id"] for item in page["items"]] == expected_ids[:50]
    assert page["next_offset"] == 50
    next_page = libraries.c.get("/v1/libraries", params={"offset": 50})
    assert next_page.status_code == 200
    assert_page(next_page.json(), 50, 50)
    assert [item["id"] for item in next_page.json()["items"]] == expected_ids[50:100]
    explicit = libraries.c.get("/v1/libraries", params={"status": "active", "limit": 50, "offset": 0}).json()
    assert explicit == page


def test_small_limit_walk_matches_full_listing(libraries):
    items, pages = _walk(libraries)
    full, _ = _walk(libraries, limit=100)
    assert items == full
    assert pages == max(1, -(-len(full) // 7))


def test_limit_boundaries_and_beyond_end(libraries):
    for limit in (1, 100):
        r = libraries.c.get("/v1/libraries", params={"limit": limit})
        assert r.status_code == 200, r.text
        assert_page(r.json(), limit, 0)
    last = libraries.c.get("/v1/libraries", params={"offset": 2147483647})
    assert last.status_code == 200 and last.json() == {"items": [], "next_offset": None}
    # Offset at the exact end yields an empty final page, not an error.
    total = len(libraries.list_all("active"))
    end = libraries.c.get("/v1/libraries", params={"offset": total}).json()
    assert end == {"items": [], "next_offset": None}
