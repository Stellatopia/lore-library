"""Black-box QMD to F22 with two sources bearing the same filename."""

import pytest
from pipeline import article_step, cite, generate, plan_step, prepared, search, topic
from query import query
from reliability import supports_fact


@pytest.mark.usefixtures("fresh")
def test_same_name_two_libraries(rig, fake, subtests):
    for color, needle, line in [("amber", "beacon", 2), ("violet", "lantern", 3)]:
        facts = ["beacon color: " + color, "lantern color: violet"]
        if line == 3:
            facts.reverse()
        raw = ("# Canyon\n" + "\n".join(facts) + "\naltitude: 812\n").encode()
        lib, (src,) = prepared(rig, sources=(("trail.md", raw),))
        lid = lib["id"]
        gap = "".join(f"\n## Marker {n}\n\n" + "Ordinary map notes. " * 32 + "\n" for n in range(28))
        doc = (
            f"# Trail\n\n{facts[0]} {cite(src, 2)}\n{facts[1]} {cite(src, 3)}\n"
            + gap
            + "\n## Location\n\nquartzlookupmarker\n"
        )
        fake.script("wiki-plan", plan_step(topic("trail", [src])))
        fake.script("wiki-01-trail", article_step("01-trail.md", doc))
        assert generate(rig, lid)["index"]["current"]

        cache = {}
        for term, key, expected in [
            (needle, needle, "snippet"),
            ("quartzlookupmarker", "beacon", "page"),
            ("quartzlookupmarker", "lantern", "page"),
            ("quartzlookupmarker", "cairn", "insufficient"),
        ]:
            with subtests.test(library=lid, term=term, target=key):
                if term not in cache:
                    cache[term] = search(rig, lid, term).json()
                data = cache[term]
                assert data["engine"] == "qmd"
                hit = data["hits"][0]
                assert bool(hit["source_refs"]) == (expected == "snippet")
                seen = []

                def request(path, data=None, text=False, seen=seen, cache=cache):
                    if path.endswith("/search"):
                        return cache[data["query"]]
                    response = rig.c.post(path, json=data) if data else rig.c.get(path)
                    response.raise_for_status()
                    if path.endswith("/resolve"):
                        seen.append(response.json())
                    return response.text if text else response.json()

                res = query(request, lid, term, lambda text, key=key: supports_fact(key, text))
                print(needle, term, key, res["path"], res["reference"])
                assert res["path"] == expected
                assert seen
                if expected == "insufficient":
                    assert res["reference"] is None
                else:
                    target = line if key == "beacon" else 5 - line
                    assert res["text"] == seen[-1]["text"] == facts[target - 2]
                    ref = res["reference"]
                    assert (
                        ref["library_id"],
                        ref["source_id"],
                        ref["start_line"],
                        ref["end_line"],
                        ref["version"],
                        ref["content_sha256"],
                    ) == (lid, src["id"], target, target, 1, src["sha256"])
        for change, error in [
            (dict(version=2), "version_mismatch"),
            (dict(content_sha256="0" * 64), "content_hash_mismatch"),
            (dict(start_line=33, end_line=33), "line_range_out_of_bounds"),
        ]:
            with subtests.test(library=lid, fault=error):
                original = dict(
                    source_id=src["id"],
                    version=1,
                    content_sha256=src["sha256"],
                    start_line=line,
                    end_line=line,
                )
                failed = rig.c.post(
                    rig.url(lid) + "/sources/resolve", json={"source_ref": original | change}
                ).json()
                assert failed["status"] == "failed" and failed["error"] == error and "text" not in failed
