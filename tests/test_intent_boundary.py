"""One piece of input. Only an explicit save through intake creates an original."""

import pytest
from test_intake import TEXT, listed
from test_personal_query import answer_step, cite, prepared, query, rejected
from test_verified_agent import FIELDS, send


@pytest.mark.usefixtures("fresh")
def test_question_correction_and_save(rigs, fake):
    rig = rigs("intent")
    library, (_, support) = prepared(rig)
    lid = library["id"]
    url = rig.url(lid)
    before = listed(rig, lid)
    material = TEXT.decode().splitlines()[2]
    fake.script("personal_query", answer_step("UNVERIFIED-CLAIM"))
    rejected(query(rig, lid, material))
    assert listed(rig, lid) == before
    wiki = url + "/wiki/01-people.md"
    page = "# People\n\n" + cite(support, 4) + "\n"
    for version, body in enumerate([page, page + "\n" + material + "\n"]):
        response = rig.c.put(
            wiki, content=body.encode(), headers={"content-type": "text/markdown", "if-match": f'"{version}"'}
        )
        assert response.status_code == 200, response.text
        assert response.json()["state"]["knowledge_revision"] == version + 1
        assert listed(rig, lid) == before
    saved = send(rig, lid, FIELDS | {"origin": "explicit user submission"})
    assert saved.status_code == 201
    assert len(listed(rig, lid)) == len(before) + 1
    receipt = rig.c.get(saved.headers["location"] + "/provenance").json()
    assert receipt["origin"] == "explicit user submission"
    assert receipt["provision"] == "agent" and receipt["verification"] == "unverified"
