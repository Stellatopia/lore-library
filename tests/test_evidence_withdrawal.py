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
    assert (before["01-people.md"]["citations"], before["01-people.md"]["unverified"]) == (1, 0)
    same = ("filename", "title", "sha256", "citations", "created_at")
    assert {k: after["01-rules.md"][k] for k in same} == {k: before["01-rules.md"][k] for k in same}
    assert before["01-rules.md"]["removed_sources"] == []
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


# -- what a removal leaves behind, reported and isolated (LL #60, batch 2) ------------------


@pytest.mark.usefixtures("fresh")
def test_listing_shows_the_citations_that_lost_their_original(rigs, fake):
    rig = rigs("ll60-live-status")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    note = "# People\n\n- Clerk: Bob Stone. " + cite(roster, 4) + "\n"
    fake.script("wiki-plan", plan_step(topic("rules", [policy, roster])))
    fake.script(
        "wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4), cite(roster, 4)))
    )
    assert generate(rig, lid)["published"] is True
    assert (
        rig.c.put(
            rig.url(lid) + "/wiki/01-people.md",
            content=note.encode("utf-8"),
            headers={"content-type": "text/markdown", "if-match": '"1"'},
        ).status_code
        == 200
    )
    before = wiki(rig, lid)
    assert before["01-rules.md"]["removed_sources"] == []
    assert before["01-rules.md"]["unverified"] == 0

    assert remove(rig, lid, policy)["status"] == "removed"

    after = wiki(rig, lid)
    rules, people = after["01-rules.md"], after["01-people.md"]
    # The dependent article: still two citations, one of them without an original, and that
    # original is named. Withdrawal is told apart from the Wiki merely being stale.
    assert (rules["citations"], rules["unverified"], rules["removed_sources"]) == (2, 1, [policy["id"]])
    assert rules["sha256"] == before["01-rules.md"]["sha256"]  # retained, not rewritten
    # The unrelated article is fully verified and names nothing.
    assert (people["citations"], people["unverified"], people["removed_sources"]) == (1, 0, [])
    assert state_of(rig, lid)["freshness"] == "possibly_stale"


@pytest.mark.usefixtures("fresh")
def test_removal_reports_how_many_articles_cite_the_original(rigs, fake):
    rig = rigs("ll60-affected-count")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    uncited = rig.c.get(rig.url(lid) + f"/sources/{roster['id']}/lifecycle")
    assert uncited.headers["affected-articles"] == "0" and uncited.headers["etag"] == '"1"'
    assert "affected" not in uncited.text  # the lifecycle body is a closed contract
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    assert generate(rig, lid)["published"] is True
    base = rig.url(lid) + f"/sources/{policy['id']}"
    current = rig.c.get(base + "/lifecycle")
    assert current.headers["affected-articles"] == "1"
    removed = rig.c.delete(base, headers={"if-match": current.headers["etag"]})
    assert removed.status_code == 200 and removed.json()["status"] == "removed"
    assert removed.headers["affected-articles"] == "1"
    assert rig.c.get(base + "/lifecycle").headers["affected-articles"] == "1"  # readable afterwards


@pytest.mark.usefixtures("fresh")
def test_search_leaves_out_an_article_left_without_its_original(rigs, fake, monkeypatch):
    rig = rigs("ll60-isolated-search")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    note = "# People\n\n- Clerk: Bob Stone. " + cite(roster, 4) + "\n"
    fake.script("wiki-plan", plan_step(topic("rules", [policy, roster])))
    fake.script(
        "wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4), cite(roster, 4)))
    )
    assert generate(rig, lid)["published"] is True
    assert (
        rig.c.put(
            rig.url(lid) + "/wiki/01-people.md",
            content=note.encode("utf-8"),
            headers={"content-type": "text/markdown", "if-match": '"1"'},
        ).status_code
        == 200
    )
    # The lexical engine is replaced by a fixed answer over the two committed articles; the
    # service, the stored articles and the citation checks are real.
    raw = [
        {
            "filename": "01-rules.md",
            "start_line": 1,
            "end_line": 8,
            "snippet": "rules",
            "rank": 1,
            "score": 2.0,
        },
        {
            "filename": "01-people.md",
            "start_line": 1,
            "end_line": 3,
            "snippet": "people",
            "rank": 2,
            "score": 1.0,
        },
    ]
    monkeypatch.setattr("lore_library.knowledge.service.qmd_adapter.search", lambda *_a, **_k: list(raw))
    service = rig.c.app.state.knowledge
    monkeypatch.setattr(service, "require_qmd", lambda: None)
    monkeypatch.setattr(service, "_index_status", lambda *_a, **_k: {"current": True})

    def hit_files():
        response = rig.c.post(rig.url(lid) + "/search", json={"query": "anything"})
        assert response.status_code == 200, response.text
        return [hit["document"]["filename"] for hit in response.json()["hits"]]

    assert hit_files() == ["01-rules.md", "01-people.md"]

    assert remove(rig, lid, policy)["status"] == "removed"

    assert hit_files() == ["01-people.md"]  # the isolated article is not retrieved; the other one is
    body = rig.c.post(rig.url(lid) + "/search", json={"query": "anything"}).text
    assert policy["id"] not in body and LIMIT not in body


@pytest.mark.usefixtures("fresh")
def test_a_replaced_original_is_not_a_withdrawal(rigs, fake):
    """Superseding is expiry by replacement; it is reported apart from an owner's removal."""
    rig = rigs("ll60-replaced")
    library, (policy, _) = prepared(rig)
    lid = library["id"]
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    assert generate(rig, lid)["published"] is True
    base = rig.url(lid) + f"/sources/{policy['id']}"
    current = rig.c.get(base + "/lifecycle")
    replaced = rig.c.post(
        base + "/versions",
        params={"filename": policy["filename"]},
        content=POLICY,
        headers={"content-type": "application/octet-stream", "if-match": current.headers["etag"]},
    )
    assert replaced.status_code == 201, replaced.text
    listed = wiki(rig, lid)["01-rules.md"]
    assert listed["removed_sources"] == [] and listed["unverified"] == 0
    assert rig.c.get(base + "/lifecycle").json()["status"] == "superseded"
