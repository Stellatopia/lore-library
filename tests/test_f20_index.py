"""LL-F20 lexical index and search (CP2 T05; IDX-01–02) with the real QMD binary.

Hits keep QMD's own rank and score, come from the snapshot matching the committed Wiki, and map to
verified UUID references that resolve in full through the public API.
"""

import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from uuid import uuid4

import pytest
from pipeline import (
    KIND,
    POLICY,
    ROSTER,
    article,
    article_step,
    cite,
    generate,
    plan_step,
    prepared,
    resolvable_in_full,
    search,
    topic,
)

from conftest import assert_problem

pytestmark = pytest.mark.usefixtures("fresh")


def indexed_library(rig, fake, sources=(("POL-001.md", POLICY),), terms=("zebra",)):
    """A library whose committed one-article Wiki is indexed and current."""
    library, metas = prepared(rig, sources=sources)
    fake.script("wiki-plan", plan_step(topic("rules", metas)))
    fake.script(
        "wiki-01-rules",
        article_step("01-rules.md", article("Rules", cite(metas[0], 4), extra=terms[0] + "\n")),
    )
    generate(rig, library["id"])
    assert rig.c.get(rig.url(library["id"]) + "/index").json()["current"] is True
    return library, metas


def test_search_keeps_qmd_rank_and_maps_hits_to_resolvable_uuid_references(rig, fake):
    library, (policy,) = indexed_library(rig, fake)
    other = rig.library()
    index = rig.c.get(rig.url(library["id"]) + "/index").json()
    assert (index["current"], index["files_indexed"], index["wiki_articles"]) == (True, 1, 1)
    assert index["engine"] == "qmd" and index["mode"] == "bm25" and index["collection"].startswith("lib-")
    body = search(rig, library["id"], "limit").json()
    assert body["engine"] == "qmd" and body["hits"]
    assert [hit["original_rank"] for hit in body["hits"]] == list(range(1, len(body["hits"]) + 1))
    assert [hit["hit_id"] for hit in body["hits"]] == [f"qmd:{n}" for n in range(1, len(body["hits"]) + 1)]
    top = body["hits"][0]
    assert top["score"]["semantics"] == "bm25" and 0 <= top["score"]["value"] < 1
    assert top["document"]["filename"] == "01-rules.md" and top["mapping_status"] == "mapped"
    assert top["title"] == "Rules"
    assert top["source_refs"] == [
        {
            "library_id": library["id"],
            "source_id": policy["id"],
            "version": 1,
            "filename": "POL-001.md",
            "start_line": 4,
            "end_line": 4,
            "content_sha256": sha256(POLICY).hexdigest(),
        }
    ]
    for hit in body["hits"]:
        assert 1 <= hit["document"]["start_line"] <= hit["document"]["end_line"]
        for reference in hit["source_refs"]:
            assert reference["library_id"] == library["id"]
            assert resolvable_in_full(rig, library["id"], reference) == "- Limit: 2,500 USD"
    assert len(search(rig, library["id"], "limit", 1).json()["hits"]) == 1  # top_k is honored
    assert len(search(rig, library["id"], "limit").json()["hits"]) <= 5  # default top_k
    # Another library shares neither the Wiki, the index nor the sources.
    assert rig.c.get(rig.url(other["id"]) + "/wiki").json() == {"items": []}
    assert search(rig, other["id"], "limit").status_code == 409


def test_search_hit_without_a_citation_in_its_span_has_missing_mapping(rig, fake):
    library, (policy,) = prepared(rig, sources=(("POL-001.md", POLICY),))
    # Separate the cited introduction from the unique search term by substantial Markdown sections.
    middle = "".join(
        f"\n## Section {n}\n\n" + "Unrelated descriptive material. " * 20 + "\n" for n in range(24)
    )
    draft = article("Rules", cite(policy, 4), extra=middle + "\n## Search target\n\nquartzlookupmarker\n")
    fake.script("wiki-plan", plan_step(topic("rules", [policy])))
    fake.script("wiki-01-rules", article_step("01-rules.md", draft))
    report = generate(rig, library["id"])
    assert report["published"] is True and report["index"]["current"] is True
    citation_line = next(n for n, line in enumerate(draft.splitlines(), 1) if "[[src:" in line)
    response = search(rig, library["id"], "quartzlookupmarker")
    assert response.status_code == 200, response.text
    hits = [
        hit
        for hit in response.json()["hits"]
        if hit["document"]["filename"] == "01-rules.md" and "quartzlookupmarker" in hit["snippet"]
    ]
    assert hits, response.text
    for hit in hits:
        document = hit["document"]
        assert not document["start_line"] <= citation_line <= document["end_line"], hit
        assert hit["mapping_status"] == "missing" and hit["source_refs"] == [], hit


def test_missing_index_rejects_search_and_ask_until_rebuilt(rig, fake, qmd_bin):
    library, _ = indexed_library(rig, fake)
    collection = rig.c.get(rig.url(library["id"]) + "/index").json()["collection"]
    home = rig.runtime / "qmd"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "QMD_"))}
    env.update(
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_DATA_HOME=str(home / "data"),
        QMD_FORCE_CPU="1",
    )
    removed = subprocess.run(
        [qmd_bin, "collection", "remove", collection],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert removed.returncode == 0, removed.stderr
    status = rig.c.get(rig.url(library["id"]) + "/index").json()
    assert (status["current"], status["files_indexed"]) == (False, 0)
    for response in (
        search(rig, library["id"], "limit"),
        rig.c.post(rig.url(library["id"]) + "/ask", json={"question": "What is the limit?"}),
    ):
        assert_problem(response, 409, KIND + "index-missing")
    rebuilt = rig.c.post(rig.url(library["id"]) + "/index")
    assert rebuilt.status_code == 200 and rebuilt.json()["current"] is True
    assert search(rig, library["id"], "limit").status_code == 200


def test_concurrent_rebuild_search_and_publish_never_mix_snapshots(rig, fake):
    library, (policy,) = indexed_library(rig, fake)
    second = rig.upload(library["id"], "ORG-001.md", ROSTER)

    def queue(term):
        fake.clear()
        fake.script("wiki-plan", plan_step(topic("rules", [policy]), topic("people", [second])))
        fake.script(
            "wiki-01-rules", article_step("01-rules.md", article("Rules", cite(policy, 4), extra=f"{term}\n"))
        )
        fake.script(
            "wiki-02-people",
            article_step("02-people.md", article("People", cite(second, 3), extra=f"shared {term}\n")),
        )

    queue("alphaq")
    assert rig.c.post(rig.url(library["id"]) + "/wiki/generate").status_code == 200
    observed, stop = [], []

    def reader():
        while not stop:
            observed.append(search(rig, library["id"], "shared"))
            time.sleep(0.01)

    with ThreadPoolExecutor(max_workers=3) as pool:
        readers = [pool.submit(reader) for _ in range(2)]
        try:
            for term in ("betaq", "alphaq", "betaq", "alphaq"):
                queue(term)
                assert rig.c.post(rig.url(library["id"]) + "/wiki/generate").status_code == 200
                rebuilt = rig.c.post(rig.url(library["id"]) + "/index")
                assert rebuilt.status_code == 200, rebuilt.text
        finally:
            stop.append(True)
        for reader_future in readers:
            reader_future.result()
    served = [response for response in observed if response.status_code == 200]
    assert served and {response.status_code for response in observed} <= {200, 409}
    for response in served:
        hits = response.json()["hits"]
        terms = {"alphaq" if "alphaq" in hit["snippet"] else "betaq" for hit in hits}
        assert len(terms) <= 1, response.text  # every hit belongs to one committed snapshot
        assert all("shared" in hit["snippet"] for hit in hits), response.text


def test_qmd_only_instance_indexes_and_searches_without_model_credentials(rigs, qmd_bin, fake):
    rig = rigs("qmd-only", qmd=qmd_bin)
    library, (policy,) = indexed_library(rig, fake)
    assert rig.marker.exists()  # the model credential command ran for generation
    rig.marker.unlink()
    rig.restart(drop=("LORE_LIBRARY_OPENCODE_BIN",))
    index = rig.url(library["id"]) + "/index"
    assert rig.c.get(index).json()["current"] is True
    assert rig.c.post(index).json()["current"] is True
    assert search(rig, library["id"], "limit").json()["hits"]
    assert rig.c.get(rig.url(library["id"]) + "/wiki/01-rules.md").status_code == 200
    assert rig.resolve(library["id"], source_id=policy["id"], start_line=4, end_line=4).status_code == 200
    assert not rig.marker.exists()  # no model credential on index, search, Wiki or source paths
    assert_problem(rig.c.post(rig.url(library["id"]) + "/wiki/generate"), 503, KIND + "runtime-unavailable")
    assert_problem(
        rig.c.post(rig.url(library["id"]) + "/ask", json={"question": "limit?"}),
        503,
        KIND + "runtime-unavailable",
    )
    assert not rig.marker.exists()


def test_index_build_is_active_only_and_reports_actual_counts(rig, fake):
    library, _ = indexed_library(rig, fake, sources=(("POL-001.md", POLICY), ("ORG-001.md", ROSTER)))
    index = rig.url(library["id"]) + "/index"
    status = rig.c.get(index).json()
    assert (status["current"], status["files_indexed"], status["wiki_articles"]) == (True, 1, 1)
    assert rig.c.post(rig.url(library["id"]) + "/archive", headers={"If-Match": '"1"'}).status_code == 200
    assert_problem(rig.c.post(index), 409, KIND + "library-archived")
    assert rig.c.get(index).json()["current"] is True  # archived libraries retain reads
    assert search(rig, library["id"], "limit").status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 501},
        {"query": 7},
        {"query": "x", "top_k": 0},
        {"query": "x", "top_k": 21},
        {"query": "x", "top_k": "5"},
        {"query": "x", "top_k": True},
        {"query": "x", "q": "x"},
        {"q": "x"},
        {},
    ],
)
def test_search_request_validation(rig, body):
    library, _ = prepared(rig, sources=(("POL-001.md", POLICY),))
    assert_problem(rig.c.post(rig.url(library["id"]) + "/search", json=body), 422, KIND + "invalid-input")
    assert_problem(
        rig.c.post(rig.url(str(uuid4())) + "/search", json={"query": "x"}), 404, KIND + "library-not-found"
    )
