"""LL #60: what the PR #54 lifecycle candidate does not yet do after an original is removed.

Real service (PostgreSQL, managed source root, served routes), scripted model, no QMD. Every test
here is EXPECTED TO FAIL on bd273351; each names the rule from #60 that does not hold. The file
name does not match ``test_*.py``, so the default run does not collect it. Run it explicitly and
read the failures; a zero exit means the behaviour has arrived:

    python -m pytest -q -p no:cacheprovider tests/evidence_gaps_ll60.py
"""

import pytest
from pipeline import article, article_step, cite, generate, plan_step, prepared, topic, wiki
from test_evidence_withdrawal import remove, resolved_line

LIMIT = "Limit: 2,500 USD"  # a statement of the policy original (line 4)


@pytest.fixture
def dependent(rigs, fake):
    """A library whose article quotes and cites a policy original that is then removed."""
    rig = rigs("ll60-gaps")
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    quoting = article(
        "Rules", cite(policy, 4), cite(roster, 4), extra=f"\nQuoted from the policy: {LIMIT}.\n"
    )
    fake.script("wiki-plan", plan_step(topic("rules", [policy, roster])))
    fake.script("wiki-01-rules", article_step("01-rules.md", quoting))
    assert generate(rig, lid)["published"] is True
    return rig, lid, policy, roster


@pytest.mark.usefixtures("fresh")
def test_stored_derivative_no_longer_reports_every_citation_as_verified(dependent):
    rig, lid, policy, roster = dependent
    assert wiki(rig, lid)["01-rules.md"]["unverified"] == 0
    assert remove(rig, lid, policy)["status"] == "removed"
    assert resolved_line(rig, lid, policy, 4)["status"] == "failed"  # the original verifies nothing
    stored = wiki(rig, lid)["01-rules.md"]
    # The article still cites the removed original, so it must not read as fully verified.
    assert stored["unverified"] >= 1, "the stored counts still say every citation is verified"


@pytest.mark.usefixtures("fresh")
def test_retained_derivative_does_not_serve_the_removed_originals_statement(dependent):
    rig, lid, policy, _ = dependent
    assert remove(rig, lid, policy)["status"] == "removed"
    served = rig.c.get(rig.url(lid) + "/wiki/01-rules.md")
    assert served.status_code == 200
    # #60 step 4: an old result must not leak the restricted source.
    assert LIMIT not in served.text, "the retained derivative still quotes the removed original"


@pytest.mark.usefixtures("fresh")
def test_removal_reports_how_many_derivatives_it_affects(dependent):
    rig, lid, policy, _ = dependent
    result = remove(rig, lid, policy)
    # #60 step 5: record the affected objects, here one derivative that lost one of two sources.
    assert result.get("affected_articles") == 1
