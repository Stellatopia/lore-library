"""LL #60 on the PR #54 lifecycle candidate: withdrawal of an original, with the real service.

PostgreSQL, the managed source root and the served routes are real; the model is the scripted
driver. QMD is not used (``rigs(name)`` without ``qmd``), so index behaviour is not asserted here.
Everything is synthetic. These checks state what the candidate does today when an original is
removed; what it does not yet do is recorded, as failing tests, in ``evidence_gaps_ll60.py``.
"""

import pytest
from pipeline import (
    POLICY,
    ROSTER,
    article,
    article_step,
    cite,
    generate,
    plan_step,
    prepared,
    topic,
    wiki,
)

NAME = "notes.md"  # the same file name in two libraries
LIMIT = "Limit: 2,500 USD"  # a statement of the policy original (line 4)


def lifecycle_of(rig, library_id, source):
    response = rig.c.get(rig.url(library_id) + f"/sources/{source['id']}/lifecycle")
    assert response.status_code == 200, response.text
    return response


def remove(rig, library_id, source):
    current = lifecycle_of(rig, library_id, source)
    removed = rig.c.delete(
        rig.url(library_id) + f"/sources/{source['id']}", headers={"if-match": current.headers["etag"]}
    )
    assert removed.status_code == 200, removed.text
    return removed.json()


def listed_ids(rig, library_id):
    response = rig.c.get(rig.url(library_id) + "/sources")
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


def state_of(rig, library_id):
    response = rig.c.get(rig.url(library_id) + "/wiki/lifecycle")
    assert response.status_code == 200, response.text
    return response.json()


def resolved_line(rig, library_id, source, line):
    body = rig.resolve(library_id, source_id=source["id"], start_line=line, end_line=line).json()
    return body


@pytest.mark.usefixtures("fresh")
def test_removing_a_same_named_original_leaves_the_other_library_usable(rigs, fake):
    rig = rigs("ll60-same-name")
    west, (policy,) = prepared(rig, sources=((NAME, POLICY),))
    east, (roster,) = prepared(rig, sources=((NAME, ROSTER),))
    assert policy["sha256"] != roster["sha256"]  # one file name, two different originals

    fake.script("wiki-plan", plan_step(topic("west-notes", [policy])))
    fake.script("wiki-01-west-notes", article_step("01-west-notes.md", article("West", cite(policy, 4))))
    assert generate(rig, west["id"])["published"] is True
    fake.script("wiki-plan", plan_step(topic("east-notes", [roster])))
    fake.script("wiki-01-east-notes", article_step("01-east-notes.md", article("East", cite(roster, 4))))
    assert generate(rig, east["id"])["published"] is True
    east_article = wiki(rig, east["id"])["01-east-notes.md"]
    assert state_of(rig, west["id"])["freshness"] == state_of(rig, east["id"])["freshness"] == "current"

    assert remove(rig, west["id"], policy)["status"] == "removed"

    # West: the removed original verifies nothing and returns no text; its derivative is retained.
    refused = resolved_line(rig, west["id"], policy, 4)
    assert refused["status"] == "failed" and "text" not in refused
    assert LIMIT not in str(refused)
    assert policy["id"] not in listed_ids(rig, west["id"])
    assert rig.c.get(rig.url(west["id"]) + f"/sources/{policy['id']}/content").status_code == 404
    assert lifecycle_of(rig, west["id"], policy).json()["status"] == "removed"
    assert rig.c.get(rig.url(west["id"]) + "/wiki/01-west-notes.md").status_code == 200
    assert state_of(rig, west["id"])["freshness"] == "possibly_stale"

    # East: an unaffected library with the same file name is untouched.
    kept = resolved_line(rig, east["id"], roster, 4)
    assert kept["status"] == "resolved" and kept["content_hash_verified"] is True
    assert "Bob Stone" in kept["text"]
    assert state_of(rig, east["id"])["freshness"] == "current"
    assert wiki(rig, east["id"])["01-east-notes.md"] == east_article
    # The retained original still verifies in the library that owns it; west's copy is not reused.
    assert resolved_line(rig, east["id"], policy, 4)["status"] == "failed"


@pytest.mark.usefixtures("fresh")
def test_removing_one_cited_original_keeps_the_other_and_the_unrelated_article(rigs, fake):
    rig = rigs("ll60-dependencies")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    dependent_text = article("Rules", cite(policy, 4), cite(roster, 4))  # loses one of its two sources
    unrelated = "# People\n\n- Clerk: Bob Stone. " + cite(roster, 4) + "\n"  # an owner-written note
    fake.script("wiki-plan", plan_step(topic("rules", [policy, roster])))
    fake.script("wiki-01-rules", article_step("01-rules.md", dependent_text))
    assert generate(rig, lid)["published"] is True
    note = rig.c.put(
        rig.url(lid) + "/wiki/01-people.md",
        content=unrelated.encode("utf-8"),
        headers={"content-type": "text/markdown", "if-match": '"1"'},
    )
    assert note.status_code == 200, note.text
    assert note.json()["state"]["knowledge_revision"] == 2
    before = wiki(rig, lid)

    assert remove(rig, lid, policy)["status"] == "removed"

    assert resolved_line(rig, lid, policy, 4)["status"] == "failed"
    assert resolved_line(rig, lid, roster, 4)["status"] == "resolved"
    # The unrelated derivative did not change; the dependent one is retained, not rewritten.
    after = wiki(rig, lid)
    assert after["01-people.md"] == before["01-people.md"]
    assert before["01-people.md"]["citations"] == 1 and before["01-people.md"]["unverified"] == 0
    assert {k: after["01-rules.md"][k] for k in ("sha256", "citations", "unverified")} == {
        k: before["01-rules.md"][k] for k in ("sha256", "citations", "unverified")
    }
    assert state_of(rig, lid)["freshness"] == "possibly_stale"


@pytest.mark.usefixtures("fresh")
def test_a_new_generation_after_removal_uses_only_the_remaining_original(rigs, fake):
    rig = rigs("ll60-regenerate")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    assert generate(rig, lid)["published"] is True
    assert remove(rig, lid, policy)["status"] == "removed"

    fake.script("wiki-plan", plan_step(topic("people", [roster])))
    fake.script("wiki-01-people", article_step("01-people.md", article("People", cite(roster, 4))))
    report = generate(rig, lid)
    assert report["published"] is True
    articles = wiki(rig, lid)
    assert list(articles) == ["01-people.md"]  # the dependent article left with the new generation
    text = rig.c.get(rig.url(lid) + "/wiki/01-people.md").text
    assert policy["id"] not in text and LIMIT not in text
    assert state_of(rig, lid)["freshness"] == "current"
    assert resolved_line(rig, lid, policy, 4)["status"] == "failed"


@pytest.mark.usefixtures("fresh")
def test_removal_needs_the_current_etag_and_happens_once(rigs):
    rig = rigs("ll60-removal-precondition")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    base = rig.url(lid) + f"/sources/{policy['id']}"
    etag = lifecycle_of(rig, lid, policy).headers["etag"]
    assert rig.c.delete(base).status_code == 428  # missing precondition
    assert rig.c.delete(base, headers={"if-match": '"99"'}).status_code == 412  # stale
    assert remove(rig, lid, policy)["status"] == "removed"
    assert rig.c.delete(base, headers={"if-match": etag}).status_code == 412  # not repeated
    assert lifecycle_of(rig, lid, policy).json()["revision"] == 2
    assert listed_ids(rig, lid) == {roster["id"]}


@pytest.mark.usefixtures("fresh")
def test_historical_read_of_the_removed_original_is_refused_under_the_current_permission(rigs):
    rig = rigs("ll60-historical")
    library, (policy, _) = prepared(rig)
    lid = library["id"]
    assert resolved_line(rig, lid, policy, 4)["status"] == "resolved"
    assert remove(rig, lid, policy)["status"] == "removed"
    # A question about an earlier time is still answered under the permission of now.
    assert resolved_line(rig, lid, policy, 4)["status"] == "failed"
    # ...and the removal itself stays readable as history.
    state = lifecycle_of(rig, lid, policy).json()
    assert state["status"] == "removed" and state["revision"] == 2
    assert "source" in state  # identity of what was removed, without serving its bytes
