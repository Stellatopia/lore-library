"""LL-F19 AI Wiki generation and publication (CP2 T04; WIKI-01–03).

A Wiki is replaced only by a complete, validly sourced plan. Any other outcome reports why and
leaves the previous Wiki and its index untouched; indexing after publication is optional.
"""

import stat
from hashlib import sha256
from uuid import uuid4

import pytest
from pipeline import (
    KIND,
    article,
    article_step,
    article_text,
    cite,
    every_citation_resolves,
    generate,
    plan_step,
    prepared,
    search,
    topic,
    wiki,
)

from conftest import assert_problem

pytestmark = pytest.mark.usefixtures("fresh")


def article_runs(fake, prefix):
    return [title for title in fake.titles() if title.startswith(prefix)]


def complete_once(rig, fake, library, policy):
    """Publish a one-article Wiki so later generations have something to preserve."""
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    report = generate(rig, library["id"])
    assert report["status"] == "complete" and report["published"] is True
    return wiki(rig, library["id"])


def test_complete_plan_publishes_a_sourced_replacement_and_current_index(rig, fake):
    library, (policy, roster) = prepared(rig)
    fake.script("wiki-plan", plan_step(topic("rules", [policy]), topic("people", [roster])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    fake.script("wiki-02-people", article_step("02-people.md", article("People", cite(roster, 3, 4))))
    report = generate(rig, library["id"])
    assert report["status"] == "complete" and report["published"] is True
    assert (report["planned_count"], report["completed_count"], report["saved_count"]) == (2, 2, 2)
    assert report["model"] and report["runs"] and not report.get("index_error")
    assert (report["index"]["current"], report["index"]["wiki_articles"]) == (True, 2)
    by_name = {item["filename"]: item for item in report["articles"]}
    assert set(by_name) == {"01-rules.md", "02-people.md"}
    assert by_name["01-rules.md"]["sources"] == [policy["id"]]
    assert all(
        item["unverified"] == 0
        and item["citations"] >= 1
        and item["attempts"] >= 1
        and item["degraded"] is False
        for item in by_name.values()
    )
    stored = wiki(rig, library["id"])
    assert set(stored) == set(by_name)
    expected = {
        "01-rules.md": article("Rules", cite(policy, 4)),
        "02-people.md": article("People", cite(roster, 3, 4)),
    }
    for name, draft in expected.items():
        response = rig.c.get(rig.url(library["id"]) + "/wiki/" + name)
        assert response.status_code == 200, response.text
        assert response.content == draft.encode("utf-8")
        assert stored[name]["sha256"] == sha256(response.content).hexdigest()
        every_citation_resolves(rig, library["id"], response.text)
    # A later complete generation replaces the whole Wiki.
    fake.clear()
    fake.script("wiki-plan", plan_step(topic("combined", [policy, roster])))
    fake.script(
        "wiki-01-combined",
        article_step("01-combined.md", article("Combined", cite(policy, 4), cite(roster, 3))),
    )
    second = generate(rig, library["id"])
    assert second["status"] == "complete" and set(wiki(rig, library["id"])) == {"01-combined.md"}
    assert (second["index"]["current"], second["index"]["wiki_articles"]) == (True, 1)


def invalid_plans(policy, foreign):
    """Plan bodies that must be rejected as a whole, with their original topic count."""
    bad = {"slug": "x", "title": "X", "sources": [str(uuid4())], "scope": "s"}
    return [
        ("no_topics", {"topics": []}, 0),
        ("not_an_object", "write about everything", 0),
        ("not_a_list", {"topics": {"slug": "x"}}, 0),
        ("topic_without_title", {"topics": [{"slug": "x", "sources": [policy["id"]], "scope": "s"}]}, 1),
        (
            "blank_scope",
            {"topics": [{"slug": "x", "title": "X", "sources": [policy["id"]], "scope": " "}]},
            1,
        ),
        ("no_sources", {"topics": [{"slug": "x", "title": "X", "sources": [], "scope": "s"}]}, 1),
        ("source_not_a_string", {"topics": [{"slug": "x", "title": "X", "sources": [7], "scope": "s"}]}, 1),
        ("unknown_source", {"topics": [dict(bad, sources=[str(uuid4())])]}, 1),
        ("foreign_library_source", {"topics": [dict(bad, sources=[foreign["id"]])]}, 1),
        ("one_invalid_among_valid", {"topics": [topic("good", [policy]), bad]}, 2),
        (
            "duplicate_identity",
            {"topics": [topic("travel-expenses", [policy]), topic("travel expenses", [policy])]},
            2,
        ),
    ]


@pytest.mark.parametrize("kind", [kind for kind, _, _ in invalid_plans({"id": "x"}, {"id": "y"})])
def test_invalid_plan_is_incomplete_and_preserves_the_previous_wiki(rig, fake, kind):
    other = rig.library()
    foreign = rig.upload(other["id"], "SECRET.md", b"# secret\n")
    library, (policy, _) = prepared(rig)
    _, plan, planned = next(item for item in invalid_plans(policy, foreign) if item[0] == kind)
    before = complete_once(rig, fake, library, policy)
    fake.clear()
    fake.script("wiki-plan", [{"call": ["POST", "/plan", {"plan": plan}]}])
    report = generate(rig, library["id"])
    assert report["status"] == "incomplete" and report["published"] is False
    assert (report["planned_count"], report["completed_count"], report["saved_count"]) == (planned, 0, 0)
    assert report["articles"] == [] and article_runs(fake, "wiki-0") == []  # no article for a bad plan
    assert isinstance(report["failure_reason"], str) and report["failure_reason"]
    assert wiki(rig, library["id"]) == before
    assert rig.c.get(rig.url(library["id"]) + "/index").json()["current"] is True
    assert search(rig, library["id"], "fact").status_code == 200


def test_plan_run_that_fails_is_incomplete(rig, fake):
    library, (policy, _) = prepared(rig)
    before = complete_once(rig, fake, library, policy)
    fake.clear()
    fake.script("wiki-plan", [{"exit": 1}])
    report = generate(rig, library["id"])
    assert report["status"] == "incomplete" and report["published"] is False
    assert (report["planned_count"], report["completed_count"], report["saved_count"]) == (0, 0, 0)
    assert report["failure_reason"] and article_runs(fake, "wiki-0") == []
    assert wiki(rig, library["id"]) == before


BAD_ARTICLES = {
    "zero_citations": "# Limits\n\nNo citation at all.\n",
    "malformed_citation": "# Limits\n\nBroken [[src:{policy}#L4\n",
    "out_of_range_after_repair": None,  # built from the source UUID below
    "cites_foreign_source": None,
    "over_400_lines_in_bounds": None,
    "blank": "# Limits\n\n\n",
}


def bad_article(kind, policy):
    if kind == "out_of_range_after_repair":
        return article("Limits", cite(policy, 999))
    if kind == "over_400_lines_in_bounds":
        return article("Limits", cite(policy, 4), cite(policy, 1, 401))
    if kind == "cites_foreign_source":
        return article("Limits", cite(policy, 4), cite({"id": str(uuid4())}, 1))
    return BAD_ARTICLES[kind].format(policy=policy["id"])


@pytest.mark.parametrize("kind", ["never_saved", *sorted(BAD_ARTICLES)])
def test_missing_or_unsourced_article_is_incomplete_and_keeps_the_previous_wiki(rig, fake, kind):
    if kind == "over_400_lines_in_bounds":
        library, (policy,) = prepared(rig, sources=(("long.md", b"evidence\n" * 401),))
    else:
        library, (policy, _) = prepared(rig)
    before = complete_once(rig, fake, library, policy)
    fake.clear()
    fake.script("wiki-plan", plan_step(topic("rules", [policy]), topic("limits", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    if kind != "never_saved":  # every repair attempt saves the same unacceptable text
        fake.script("wiki-02-limits", *[article_step("02-limits.md", bad_article(kind, policy))] * 3)
    report = generate(rig, library["id"])
    assert report["status"] == "incomplete" and report["published"] is False
    assert (report["planned_count"], report["completed_count"]) == (2, 1)
    assert report["saved_count"] == (1 if kind == "never_saved" else 2)
    assert report["failure_reason"] and "UNVERIFIED" not in "".join(
        article_text(rig, library["id"], name) for name in wiki(rig, library["id"])
    )
    assert wiki(rig, library["id"]) == before
    assert rig.c.get(rig.url(library["id"]) + "/index").json()["current"] is True


@pytest.mark.parametrize("saved", [True, False])
def test_focused_retry_retains_required_scope_or_keeps_previous_wiki(rig, fake, saved):
    scope = (
        "Restate the explicit rules of these documents."
        if saved
        else "Derive the spend total of every record and list each approval deviation."
    )
    library, (policy, _) = prepared(rig)
    before = complete_once(rig, fake, library, policy)
    fake.clear()
    fake.script("wiki-plan", plan_step(topic("limits", [policy], scope)))
    draft = article("Limits", cite(policy, 4))
    fake.script("wiki-01-limits", [], [], article_step("01-limits.md", draft) if saved else [])
    report = generate(rig, library["id"])
    prompts = fake.prompts("wiki-01-limits")
    assert len(prompts) == 3 and len(set(prompts)) == 3
    assert all(scope in prompt for prompt in prompts)
    assert report["planned_count"] == 1
    assert report["saved_count"] == report["completed_count"] == int(saved)
    assert report["status"] == ("complete" if saved else "incomplete")
    assert report["published"] is saved
    if saved:
        assert report["articles"][0]["degraded"] is False
        assert article_text(rig, library["id"], "01-limits.md") == draft
    else:
        assert wiki(rig, library["id"]) == before
        assert rig.c.get(rig.url(library["id"]) + "/index").json()["current"] is True


def test_planned_saved_and_completed_counts_are_reported_separately(rig, fake):
    library, (policy, roster) = prepared(rig)
    unsourced = article_step("02-people.md", "# People\n\nNo evidence.\n")
    fake.script(
        "wiki-plan", plan_step(topic("rules", [policy]), topic("people", [roster]), topic("limits", [policy]))
    )
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    fake.script("wiki-02-people", unsourced, unsourced, unsourced)
    report = generate(rig, library["id"])
    assert report["status"] == "incomplete" and report["published"] is False
    assert (report["planned_count"], report["saved_count"], report["completed_count"]) == (3, 2, 1)


def test_archive_during_generation_rejects_publication(rig, fake):
    library, (policy, _) = prepared(rig)
    before = complete_once(rig, fake, library, policy)
    fake.clear()
    fake.script("wiki-plan", plan_step(topic("limits", [policy])))
    fake.script(
        "wiki-01-limits",
        [
            {"http": ["POST", rig.url(library["id"]) + "/archive", {"If-Match": '"1"'}]},
            *article_step("01-limits.md", article("Limits", cite(policy, 4))),
        ],
    )
    response = rig.c.post(rig.url(library["id"]) + "/wiki/generate")
    assert_problem(response, 409, KIND + "library-archived")
    assert rig.c.get(rig.url(library["id"]) + "/index").json()["current"] is True
    assert wiki(rig, library["id"]) == before  # still readable, unchanged
    assert rig.c.get(rig.url(library["id"])).json()["status"] == "archived"
    assert_problem(rig.c.post(rig.url(library["id"]) + "/wiki/generate"), 409, KIND + "library-archived")


def flaky_qmd(directory, real, *, dies):
    """The real QMD behind a wrapper whose ``update`` fails or is killed while a marker exists."""
    marker, wrapper = directory / "fail-update", directory / "qmd"
    failure = "kill -9 $$" if dies else 'echo "injected update failure" >&2; exit 1'
    wrapper.write_text(
        f'#!/bin/sh\nif [ "$1" = update ] && [ -f "{marker}" ]; then {failure}; fi\nexec "{real}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    return wrapper, marker


@pytest.mark.parametrize("dies", [False, True])
def test_failed_rebuild_leaves_the_index_not_current_and_recovers_without_the_model(
    rigs, qmd_bin, fake, tmp_path_factory, dies
):
    wrapper, marker = flaky_qmd(tmp_path_factory.mktemp("qmd-wrapper"), qmd_bin, dies=dies)
    rig = rigs("flaky-index", qmd=str(wrapper))
    library, (policy, _) = prepared(rig)

    def publish(term):
        fake.script("wiki-plan", plan_step(topic("rules", [policy])))
        fake.script(
            "wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4), extra=term + "\n"))
        )

    publish("zebra")
    assert generate(rig, library["id"])["index"]["current"] is True
    fake.clear()
    marker.touch()
    publish("yak")
    second = generate(rig, library["id"])
    # The valid Wiki is committed although indexing failed.
    assert second["status"] == "complete" and second["published"] is True
    assert isinstance(second.get("index_error"), str) and second["index_error"]
    stored = wiki(rig, library["id"])
    assert "yak" in article_text(rig, library["id"], "01-rules.md")
    index = rig.url(library["id"]) + "/index"
    assert rig.c.get(index).json()["current"] is False
    for query in ("zebra", "yak"):
        assert_problem(search(rig, library["id"], query), 409, KIND + "index-missing")
    rig.restart()
    assert rig.c.get(index).json()["current"] is False  # a new process does not trust it either
    marker.unlink()
    runs = fake.titles()
    rebuilt = rig.c.post(index)
    assert rebuilt.status_code == 200 and rebuilt.json()["current"] is True
    assert wiki(rig, library["id"]) == stored and fake.titles() == runs  # no regeneration
    hits = search(rig, library["id"], "yak").json()["hits"]
    assert hits and "yak" in hits[0]["snippet"]
    assert search(rig, library["id"], "zebra").json()["hits"] == []


def test_model_only_instance_commits_the_wiki_and_reports_index_unavailable(rigs, fake):
    rig = rigs("model-only")
    library, (policy, _) = prepared(rig)
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4))))
    report = generate(rig, library["id"])
    assert report["index_error"] == "runtime-unavailable" and "index" not in report
    assert set(wiki(rig, library["id"])) == {"01-rules.md"}
    assert_problem(rig.c.get(rig.url(library["id"]) + "/index"), 503, KIND + "runtime-unavailable")
    assert_problem(search(rig, library["id"], "fact"), 503, KIND + "runtime-unavailable")
