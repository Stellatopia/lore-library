"""Copy into a disposable #114 tests/ and include #113 lab in PYTHONPATH.
Run with the project's isolated Postgres and QMD fixtures. No model.
"""

import base64
import hashlib
from urllib.parse import urlsplit

import pytest
from pipeline import cite
from query import fetch, query
from test_verified_agent import CLAIM, FIELDS, send


@pytest.mark.usefixtures("fresh")
def test_rule_pair_through_served_search(rigs, qmd_bin):
    rig = rigs("dated-search", qmd=qmd_bin)
    lid = rig.library()["id"]
    sources = []
    for color, start in [("amber", "2024-01-01"), ("violet", "2024-03-01")]:
        fact = "beacon color: " + color
        raw = ("# Beacon\n\n" + fact + "\n").encode()
        response = send(
            rig,
            lid,
            FIELDS
            | dict(
                original=base64.b64encode(raw).decode(),
                sha256=hashlib.sha256(raw).hexdigest(),
                statements=[CLAIM | dict(claimed_text=fact)],
                published_at=None,
                valid_from=start,
                basis="Synthetic notice",
            ),
        )
        assert response.status_code == 201
        sources.append(response.json())
    a, b = sources
    assert a["id"] != b["id"]
    page = "# Beacon\n\nBeacon rules " + cite(b, 3) + " " + cite(a, 3) + "\n"
    write = rig.c.put(
        rig.url(lid) + "/wiki/01-beacon.md",
        content=page.encode(),
        headers={"content-type": "text/markdown", "if-match": '"0"'},
    )
    assert write.status_code == 200 and write.json()["index_current"]
    request = fetch(urlsplit(str(rig.base_url)).port)
    for date, expected, color in [("2024-02-29", a, "amber"), ("2024-03-01", b, "violet")]:
        result = query(
            request,
            lid,
            "beacon",
            lambda text: text.startswith("beacon color: "),
            as_of=date,
            rule_case=dict(general_id=a["id"], exception_id=b["id"], condition=True),
        )
        assert result["text"] == "beacon color: " + color
        assert result["reference"]["source_id"] == expected["id"]
        assert result["reference"]["published"] is None
        assert result["reference"]["valid_from"] == ("2024-01-01" if expected == a else "2024-03-01")
