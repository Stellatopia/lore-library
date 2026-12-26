"""One immutable Wiki change per compilation, using temporary Git libraries and synthetic evidence."""

import json
from hashlib import sha256

import pytest

from lore_library import frontmatter
from lore_library.citations import Citation, parse_article
from lore_library.files_compile import article_text
from lore_library.files_index import marks_of
from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.wiki_candidates import WikiCandidates

ORIGINAL = "Jade orbits Amber.\nJade circles Amber.\n"
RAW, DATA = raw_file("orbits.md", ORIGINAL.encode(), ingested="2026-01-01")
PATHS = [f"wiki/topics/orbit-{i}.md" for i in range(8)]
RELATIONS = "lore/relations.jsonl"


def article(body="Jade moves", *, verb="orbits", line=1, day="2026-01-01"):
    relation = {
        "subject": "Jade",
        "subject_type": "moon",
        "verb": verb,
        "object": "Amber",
        "object_type": "planet",
        "evidence": "k1",
    }
    fields = {"title": "Orbit", "updated": day, "sources": [RAW], "lore_relations": [relation]}
    citation = Citation("k1", RAW, line, line, ORIGINAL.splitlines()[line - 1])
    return article_text(
        frontmatter.dump(fields), body + ".[^k1]", [citation], "wiki/topics", [(RAW, "")], {}, []
    ).encode()


@pytest.fixture
def library(tmp_path):
    with DiskLibrary.create(tmp_path / "one", name="one") as lib:
        lib.apply(
            {RAW: DATA, PATHS[0]: article("Old"), PATHS[1]: article("Remove"), RELATIONS: b"[]\n"},
            "compile",
            "Synthetic baseline",
        )
        yield lib


def baseline(library):
    paths = [RAW, *(row["path"] for row in library.articles())]
    return {path: sha256(library.read_bytes(path)).hexdigest() for path in paths}


def test_one_batch_survives_reopen_without_publishing_or_affecting_qmd(library, tmp_path):
    runtime = tmp_path / "runtime"
    base = baseline(library)
    revision = library.revision()
    marks = marks_of(library.git, "wiki")
    changes = dict.fromkeys(PATHS, article())
    changes[PATHS[1]] = None
    batch = WikiCandidates(runtime, library).register(changes, base)
    assert batch["library_id"] == library.wiki_id
    assert [item["path"] for item in batch["items"]] == PATHS
    update, drop, *creates = batch["items"]
    assert [item["action"] for item in batch["items"]] == ["update", "remove", *(["create"] * 6)]
    assert update["base_sha256"] == base[PATHS[0]]
    assert update["before"] == article("Old").decode()
    assert drop["before"] == article("Remove").decode() and drop["text"] is None
    assert all(item["base_sha256"] is None for item in creates)
    preview = parse_article(update["text"], "wiki/topics")
    assert "Jade moves" in preview.body
    assert preview.citations[0].quote == "Jade orbits Amber."
    assert preview.frontmatter["lore_relations"][0]["verb"] == "orbits"
    record = library.sources()[0]
    assert batch["sources"][RAW] == {
        "source_id": record["source_id"],
        "version": library.source_versions()[RAW],
        "content_sha256": record["content_sha256"],
        "file_sha256": base[RAW],
    }
    store = WikiCandidates(runtime, library)
    assert store.pending(batch["change_id"]) == batch
    assert store.register(dict(reversed(changes.items())), base) == batch
    assert baseline(library) == base and library.read_bytes(RELATIONS) == b"[]\n"
    assert library.revision() == revision and marks_of(library.git, "wiki") == marks
    assert not list(runtime.rglob("*.md"))


def test_unchanged_files_and_generated_dates_do_not_open_a_batch(library, tmp_path):
    store = WikiCandidates(tmp_path / "runtime", library)
    base = baseline(library)
    unchanged = {PATHS[0]: article("Old", day="2026-01-02"), PATHS[1]: article("Remove")}
    assert store.register(unchanged, base) is None
    assert store.pending() is None
    batch = store.register({**unchanged, PATHS[2]: article()}, base)
    assert [item["path"] for item in batch["items"]] == [PATHS[2]]
    assert store.register({PATHS[2]: article(day="2026-01-03")}, base) == batch
    assert store.register(unchanged, base) is None
    assert store.pending(batch["change_id"]) is None


def test_any_item_or_membership_change_replaces_the_whole_batch(library, tmp_path):
    store = WikiCandidates(tmp_path / "runtime", library)
    base = baseline(library)
    changes = dict.fromkeys(PATHS, article())
    seen = set()
    for replacement in (
        article(),
        article(verb="circles"),
        article(verb="circles", line=2),
        article("Changed", verb="circles", line=2),
        article(),
    ):
        changes[PATHS[-1]] = replacement
        batch = store.register(changes, base)
        assert batch["change_id"] not in seen
        assert len(batch["items"]) == 8 and store.pending() == batch
        assert all(store.pending(old) is None for old in seen)
        seen.add(batch["change_id"])
    changes.pop(PATHS[-1])
    smaller = store.register(changes, base)
    assert len(smaller["items"]) == 7 and smaller["change_id"] not in seen
    assert store.pending(batch["change_id"]) is None
    with pytest.raises(ValueError):
        store.record_rejection(batch["change_id"], "late")
    assert store.pending() == smaller


def test_rejected_snapshot_and_reason_are_retained_without_reopening(library, tmp_path):
    runtime = tmp_path / "runtime"
    store = WikiCandidates(runtime, library)
    base = baseline(library)
    changes = {PATHS[0]: article(), PATHS[1]: None}
    first = store.register(changes, base)
    key = first["change_id"]
    with pytest.raises(ValueError):
        store.record_rejection(key, "  ")
    assert store.pending() == first
    rejected = store.record_rejection(key, "引用不完整")
    assert store.pending() is None
    assert store.register(changes, base) == rejected
    assert rejected["reason"] == "引用不完整" and rejected["items"] == first["items"]
    assert store.record_rejection(key, "引用不完整") == rejected
    with pytest.raises(ValueError):
        store.record_rejection(key, "覆盖原原因")
    new = store.register({PATHS[0]: article(line=2), PATHS[1]: None}, base)
    assert new["reason"] is None and new["change_id"] != key
    assert new["last_rejection"] == {"change_id": key, "reason": "引用不完整"}
    assert store.pending(key) is None and store.pending() == new
    store.record_rejection(new["change_id"], "再核对")
    later = store.register({PATHS[1]: None}, base)
    assert later["last_rejection"]["reason"] == "再核对"
    assert WikiCandidates(runtime, library).preview(key) == rejected
    assert store.preview(new["change_id"])["reason"] == "再核对"
    assert baseline(library) == base


def test_same_titles_and_paths_are_isolated_by_library_id(library, tmp_path):
    runtime = tmp_path / "runtime"
    store = WikiCandidates(runtime, library)
    changes = {PATHS[2]: article()}
    first = store.register(changes, baseline(library))
    with DiskLibrary.create(tmp_path / "two", name="one") as other:
        other.apply({RAW: DATA}, "upload", "Same original")
        separate = WikiCandidates(runtime, other)
        assert separate.pending() is None
        second = separate.register(changes, baseline(other))
        assert second["library_id"] != first["library_id"] and second["change_id"] != first["change_id"]
        assert separate.preview(first["change_id"]) is None
        separate.record_rejection(second["change_id"], "wrong orbit")
        assert store.preview(second["change_id"]) is None
        assert store.pending() == first


def test_failed_snapshot_preserves_previous_batch(library, tmp_path, monkeypatch):
    store = WikiCandidates(tmp_path / "runtime", library)
    base = baseline(library)
    first = store.register({PATHS[0]: article()}, base)
    for path in (RAW, RELATIONS, "wiki/topics/_index.md", "wiki/../topic.md"):
        with pytest.raises(ValueError):
            store.register({PATHS[0]: article("Changed"), path: None}, base)
    for path in (RAW, PATHS[1]):
        with pytest.raises(ValueError, match="changed during compile"):
            store.register({PATHS[0]: article("Changed"), PATHS[1]: None}, {**base, path: "stale"})

    def fail_replace(*args, **kwargs):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", fail_replace)
        with pytest.raises(OSError, match="interrupted"):
            store.register({PATHS[1]: None}, base)
    assert store.pending() == first
    assert baseline(library) == base
    assert not list(tmp_path.rglob("*.part"))


def test_changed_base_requires_a_new_version_even_for_the_same_proposal(library, tmp_path):
    store = WikiCandidates(tmp_path / "runtime", library)
    changes = {PATHS[0]: article(), PATHS[1]: None}
    first = store.register(changes, baseline(library))
    library.apply({PATHS[1]: article("Corrected")}, "compile", "Changed removal target")
    second = store.register(changes, baseline(library))
    assert second["change_id"] != first["change_id"]
    assert store.pending(first["change_id"]) is None
    assert second["items"][1]["before"] == article("Corrected").decode()


def test_incomplete_saved_batch_cannot_be_used_under_the_original_id(library, tmp_path):
    runtime = tmp_path / "runtime"
    store = WikiCandidates(runtime, library)
    batch = store.register(dict.fromkeys(PATHS, article()), baseline(library))
    (path,) = runtime.rglob("current.json")
    saved = json.loads(path.read_bytes())
    saved["items"].pop()
    path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="damaged"):
        store.pending(batch["change_id"])


def test_runtime_inside_the_library_is_refused(library):
    with pytest.raises(ValueError):
        WikiCandidates(library.path / "wiki", library).register({PATHS[0]: article()}, baseline(library))
    assert not (library.path / "wiki/wiki-candidates").exists()
