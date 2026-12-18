"""Candidate LC-03 delta. Keep the original lifecycle baseline and audit record."""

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
    search,
    topic,
    wiki,
)
from test_evidence_withdrawal import remove


@pytest.mark.usefixtures("fresh")
def test_withdrawal_projects_only_supported_articles(rigs, fake, qmd_bin):
    rig = rigs("lc-projection", qmd=qmd_bin)
    library, (policy, roster) = prepared(rig)
    lid = library["id"]
    url = rig.url(lid) + "/wiki/"
    name = "01-rules.md"
    secret = "quartzsecret"

    def write(file, text, rev):
        r = rig.c.put(
            url + file,
            content=text.encode(),
            headers={"content-type": "text/markdown", "if-match": f'"{rev}"'},
        )
        assert r.status_code == 200 and r.json()["index_current"], r.text

    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script(
        "wiki-01-rules",
        article_step(name, article(secret, cite(policy, 4), extra="beaconsignal beaconsignal " + secret)),
    )
    assert generate(rig, lid)["published"]
    fake.clear()
    write("02-other.md", "# Control\n\nbeaconsignal " + cite(roster, 4), 1)
    assert secret in rig.c.get(url + name).text
    assert search(rig, lid, secret).json()["hits"]
    assert remove(rig, lid, policy)["status"] == "removed"
    result = rig.c.get(url + name)
    assert result.status_code == 200 and secret not in result.text
    assert "no-store" in result.headers["cache-control"]
    item = wiki(rig, lid)[name]
    assert secret not in str(item) and item["removed_sources"] == [policy["id"]]
    assert not search(rig, lid, secret).json()["hits"]
    assert search(rig, lid, "beaconsignal", 1).json()["hits"][0]["document"]["filename"] == "02-other.md"
    assert all(secret not in p.read_text() for p in rig.runtime.rglob(name))
    bad = ref(policy, 4)
    fake.script("ask", [*read_step(bad), *answer_step(secret, bad)])
    reply = ask(rig, lid, "Is there support?")
    assert secret not in str(reply) and reply["references"] == []
    write(name, "# Updated\n\nnewfact " + cite(roster, 4), 2)
    assert "newfact" in rig.c.get(url + name).text
    assert search(rig, lid, "newfact").json()["hits"]


def test_filtered_top_hit_does_not_hide_next_rank(monkeypatch):
    from lore_library.knowledge import service

    knowledge = service.KnowledgeService(None, None, object())
    articles = [dict(filename=f"0{i}-entry.md", title="Entry", content=str(i)) for i in (1, 2)]
    monkeypatch.setattr(knowledge, "articles", lambda _: articles)
    monkeypatch.setattr(knowledge, "require_qmd", lambda: None)
    monkeypatch.setattr(knowledge, "_index_status", lambda *_: {"current": True})
    monkeypatch.setattr(
        knowledge,
        "verify_citations",
        lambda _, text: [{"status": "unverified", "error": "source_not_found"}] if text == "1" else [],
    )
    raw = [
        dict(
            filename=a["filename"],
            rank=i,
            score=1.0,
            snippet="private" if i == 1 else "safe",
            start_line=1,
            end_line=1,
        )
        for i, a in enumerate(articles, 1)
    ]
    monkeypatch.setattr(service.qmd_adapter, "search", lambda _s, _l, _q, n: raw[:n])
    hits = knowledge.search("scope", "term", 1)["hits"]
    assert [(hit["original_rank"], hit["snippet"]) for hit in hits] == [(2, "safe")]
