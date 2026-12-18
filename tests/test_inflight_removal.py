"""Only final references are reported by the model. Revoke one unreported input during the run."""

import pytest
from pipeline import (
    answer_step,
    article,
    article_step,
    ask,
    cite,
    generate,
    plan_step,
    prepared,
    read_step,
    ref,
    topic,
)
from test_evidence_withdrawal import lifecycle_of


@pytest.mark.usefixtures("fresh")
def test_mixed_answer_after_withdrawal(rig, fake):
    library, (removed, remaining) = prepared(rig)
    lid = library["id"]
    root = rig.url(lid)
    fake.script("wiki-plan", plan_step(topic("people", [remaining])))
    fake.script("wiki-01-people", article_step("01-people.md", article("People", cite(remaining, 4))))
    assert generate(rig, lid)["published"]
    fake.clear()
    current = lifecycle_of(rig, lid, removed)
    source_path = root + "/sources/" + removed["id"]
    keep = ref(remaining, 4)
    old = ref(removed, 4)
    # The fixture issues a separate, non-tool HTTP request to the disposable local service
    # exactly between read and reply. The answer mentions an old fact but cites only a live one.
    fake.script(
        "ask",
        [
            *read_step(old, keep),
            {"http": ["DELETE", source_path, {"if-match": current.headers["etag"]}]},
            *answer_step("staleclaim 2,500 USD", keep),
        ],
    )
    result = ask(rig, lid, "Who can use the purchase limit?")
    assert [x["response"]["status"] for x in fake.calls("/resolve")] == ["resolved", "resolved"]
    assert fake.calls(source_path)[0]["status"] == 200
    assert lifecycle_of(rig, lid, removed).json()["status"] == "removed"
    assert result["run_ok"] is True
    assert "staleclaim" not in str(result)
    assert result["grounding_status"] == "insufficient_evidence"
    assert not result["references"]
    fake.script("ask", [*read_step(keep), *answer_step("still current", keep)])
    assert ask(rig, lid, "People?")["grounding_status"] == "grounded"


@pytest.mark.usefixtures("fresh")
def test_ask_on_manual_page_without_prior_generation(rigs, fake, qmd_bin):
    rig = rigs("manual-cold", qmd=qmd_bin)
    library, (_, remaining) = prepared(rig)
    lid = library["id"]
    root = rig.url(lid)
    page = "# People\n\n" + cite(remaining, 4) + "\n"
    assert (
        rig.c.put(
            root + "/wiki/01-people.md",
            content=page.encode(),
            headers={"content-type": "text/markdown", "if-match": '"0"'},
        ).status_code
        == 200
    )
    keep = ref(remaining, 4)
    fake.script("ask", [*read_step(keep), *answer_step("still current", keep)])
    assert ask(rig, lid, "People?")["grounding_status"] == "grounded"
