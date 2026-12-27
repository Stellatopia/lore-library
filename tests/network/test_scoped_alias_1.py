"""Personal aliases on real local decisions, without a network or model."""

import json
from dataclasses import asdict
from datetime import date

import pytest
from network.test_entity_mentions import PATH as ARTICLE
from network.test_entity_mentions import wiki

from lore_library import files_decisions as decisions
from lore_library.files_mentions import library_mentions
from lore_library.library_disk import DiskLibrary, raw_file


def seed(library, label, *, first="甲院"):
    names = [label + name for name in (first, "甲所", "乙院", "乙所")]
    quote = "、".join(names) + "。"
    path, data = raw_file(f"{label}.md", f"记录\n{quote}\n".encode(), ingested=date(2026, 1, 1))
    library.apply({path: data}, "upload", "synthetic source")
    wiki(library, {"k1": quote}, [], aliases=names)
    hits, errors = library_mentions(library)
    assert not errors and [hit.name for hit in hits] == names
    rows = [
        dict(left=[asdict(a)], right=[asdict(b)], status="same", origin="human", reason="manual_confirmation")
        for a, b in ((hits[0], hits[1]), (hits[2], hits[3]))
    ]
    data = json.dumps(dict(decisions=rows, truncated=False), ensure_ascii=False).encode()
    library.apply({decisions.PATH: data}, "review", "synthetic confirmations")
    return hits[0].source


@pytest.fixture
def local(tmp_path):
    with DiskLibrary.create(tmp_path / "a", name="a") as library:
        ref = seed(library, "本地")
        yield library, ref


def selection(library, index=0):
    revision, pairs, _ = decisions.review_page_data(library)
    return revision, pairs[index][0]


def test_save_only_explicit_local_text_and_retry(local, tmp_path):
    library, ref = local
    request = selection(library)
    alias = "新称"
    original = library.read_bytes(ref.path), library.read_bytes(ARTICLE)
    first, second = decisions.library_decisions(library)

    def allowed(target, token, text):
        return (target, token, text) == (library.wiki_id, request[1], alias)

    with DiskLibrary.create(tmp_path / "b", name="b") as other:
        private = seed(other, "私密")
        before = other.revision(), other.read_bytes(decisions.PATH)
        revision = library.revision()
        save = decisions.save_library_alias
        assert save(other, *request, alias, authorize=allowed, approved={private}) == "denied"
        assert save(library, *selection(other), alias, authorize=lambda *_: True, approved={ref}) == "stale"
        for text in ("私密甲院", private.path, private.source_id, other.wiki_id):
            assert save(library, *request, text, authorize=allowed, approved={ref}) == "denied"
        assert library.revision() == revision
        assert save(library, *request, alias, authorize=allowed, approved={ref}) == "saved"
        assert save(library, *request, alias, authorize=allowed, approved={ref}) == "exists"
        assert library.revision() == revision + 1
        assert before == (other.revision(), other.read_bytes(decisions.PATH))
    assert decisions.library_decisions(library) == [dict(first, saved_aliases=[alias]), second]
    assert original == (library.read_bytes(ref.path), library.read_bytes(ARTICLE))
    assert decisions.library_decisions(library, approved=set()) == []


def test_conflict_and_withdrawal(local):
    library, ref = local
    save = decisions.save_library_alias
    options = dict(authorize=lambda *_: True, approved={ref})
    assert save(library, *selection(library), "Academy", **options) == "saved"
    before = library.revision(), library.read_bytes(decisions.PATH)
    assert save(library, *selection(library), "ACADEMY", **options) == "exists"
    assert save(library, *selection(library, 1), "academy", **options) == "conflict"
    assert before == (library.revision(), library.read_bytes(decisions.PATH))
    decisions.review_decision(library, *selection(library), "withdraw")
    assert "saved_aliases" not in decisions.library_decisions(library)[0]
    revision = library.revision()
    assert save(library, *selection(library), "Academy", **options) == "stale"
    assert library.revision() == revision


def test_recheck_permission_and_current_evidence(local):
    library, ref = local
    request = selection(library)
    save = decisions.save_library_alias
    before = library.revision(), library.read_bytes(decisions.PATH)
    assert save(library, *request, "别称", authorize=lambda *_: False, approved={ref}) == "denied"
    assert save(library, *request, "别称", authorize=lambda *_: True, approved=set()) == "stale"
    assert before == (library.revision(), library.read_bytes(decisions.PATH))
    with pytest.raises(ValueError):
        save(library, *request, "别称\n私密", authorize=lambda *_: True, approved={ref})
    decisions.review_decision(library, *request, "different")
    revision = library.revision()
    assert save(library, *selection(library), "别称", authorize=lambda *_: True, approved={ref}) == "stale"
    assert library.revision() == revision
    decisions.review_decision(library, *selection(library), "same")
    request = selection(library)
    before = library.revision(), library.read_bytes(decisions.PATH)
    library.apply({ref.path: None}, "delete", "removed")
    revision = library.revision()
    for version in (request[0], revision):
        assert (
            save(library, version, request[1], "别称", authorize=lambda *_: True, approved={ref}) == "stale"
        )
    assert (library.revision(), library.read_bytes(decisions.PATH)) == (revision, before[1])


@pytest.mark.parametrize(("original", "equivalent"), [("Cafe\u0301", "Café"), ("Ｓtraße", "STRASSE")])
def test_alias_normalization_only_for_comparison(local, original, equivalent):
    library, ref = local
    save = decisions.save_library_alias

    def allowed(target, token, text):
        return text == original

    request = selection(library)
    assert save(library, *request, equivalent, authorize=allowed, approved={ref}) == "denied"
    assert save(library, *request, original, authorize=allowed, approved={ref}) == "saved"
    assert decisions.library_decisions(library)[0]["saved_aliases"] == [original]
    before = library.revision(), library.read_bytes(decisions.PATH)
    options = dict(authorize=lambda *_: True, approved={ref})
    assert save(library, *selection(library), equivalent, **options) == "exists"
    assert save(library, *selection(library, 1), equivalent, **options) == "conflict"
    assert before == (library.revision(), library.read_bytes(decisions.PATH))
