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
def test_split_served_search(rigs, qmd_bin):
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
    for index, source in enumerate([a, b]):
        page = "# Beacon\n\nBeacon rules " + cite(source, 3) + "\n"
        write = rig.c.put(
            rig.url(lid) + f"/wiki/0{index + 1}-beacon.md",
            content=page.encode(),
            headers={"content-type": "text/markdown", "if-match": f'"{index}"'},
        )
        assert write.status_code == 200 and write.json()["index_current"]
    request = fetch(urlsplit(str(rig.base_url)).port)
    observed = []

    def ordered(path, data=None, text=False):
        result = request(path, data, text)
        if path.endswith("/search"):
            hits = result["hits"]
            assert len(hits) == 2 and all(len(h["source_refs"]) == 1 for h in hits)
            hits.sort(key=lambda h: h["document"]["filename"], reverse=reverse)
            observed.append([h["source_refs"][0]["source_id"] for h in hits])
        return result

    for reverse in (False, True):
        for date, condition, expected in [
            ("2024-03-01", True, b),
            ("2024-03-01", False, a),
            ("2024-03-01", None, None),
            ("2024-02-29", True, a),
        ]:
            result = query(
                ordered,
                lid,
                "beacon",
                lambda text: text.startswith("beacon color: "),
                as_of=date,
                rule_case=dict(general_id=a["id"], exception_id=b["id"], condition=condition),
            )
            assert observed[-1] == ([b["id"], a["id"]] if reverse else [a["id"], b["id"]])
            if expected is None:
                assert result == {"path": "clarify", "reference": None}
            else:
                assert result["reference"] is not None, result
                assert result["reference"]["source_id"] == expected["id"]
                assert result["text"] == "beacon color: " + ("amber" if expected == a else "violet")
