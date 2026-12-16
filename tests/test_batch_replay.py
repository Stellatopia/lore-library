"""Black-box QMD to F22 with two sources bearing the same filename."""

import pytest
from pipeline import article_step, cite, generate, plan_step, prepared, search, topic
from query import query
from reliability import supports_fact


@pytest.mark.usefixtures("fresh")
def test_same_name_two_libraries(rig, fake):
    for color, needle in [("amber", "beacon"), ("violet", "lantern")]:
        raw = f"# Canyon\n{needle} color: {color}\naltitude: 812\n".encode()
        lib, (src,) = prepared(rig, sources=(("trail.md", raw),))
        lid = lib["id"]
        gap = "".join(f"\n## Marker {n}\n\n" + "Ordinary map notes. " * 32 + "\n" for n in range(28))
        doc = (
            f"# Trail\n\n{needle} color: {color} {cite(src, 2)}\n"
            + gap
            + "\n## Location\n\nquartzlookupmarker\n"
        )
        fake.script("wiki-plan", plan_step(topic("trail", [src])))
        fake.script("wiki-01-trail", article_step("01-trail.md", doc))
        assert generate(rig, lid)["index"]["current"]

        for term, key, expected in [
            (needle, needle, "snippet"),
            ("quartzlookupmarker", needle, "page"),
            ("quartzlookupmarker", "cairn", "insufficient"),
        ]:
            data = search(rig, lid, term).json()
            assert data["engine"] == "qmd"
            hit = data["hits"][0]
            assert bool(hit["source_refs"]) == (expected == "snippet")
            seen = []

            def request(path, data=None, text=False, seen=seen):
                response = rig.c.post(path, json=data) if data else rig.c.get(path)
                response.raise_for_status()
                if path.endswith("/resolve"):
                    seen.append(response.json())
                return response.text if text else response.json()

            res = query(request, lid, term, lambda text, key=key: supports_fact(key, text))
            print(needle, term, key, res["path"], res["reference"])
            assert res["path"] == expected
            assert seen and seen[-1]["text"] == f"{needle} color: {color}"
            if expected == "insufficient":
                assert res["reference"] is None
            else:
                ref = res["reference"]
                assert (
                    ref["library_id"],
                    ref["source_id"],
                    ref["start_line"],
                    ref["end_line"],
                    ref["version"],
                    ref["content_sha256"],
                ) == (lid, src["id"], 2, 2, 1, src["sha256"])
