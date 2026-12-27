"""#635. A temporary disk library, with scripted compile replies and no model server."""

import hashlib
import json
from dataclasses import replace
from datetime import date

import pytest
from test_wiki_generate import (
    SLUG,
    compiled,  # noqa: F401 - fixture
    generate,
    one_article_reply,
    plan_reply,
    upload_source,
    write_reply,
)

from lore_library import frontmatter
from lore_library.citations import Citation, RawSource, check_citation
from lore_library.files_compile import survey
from lore_library.files_mentions import _passage, library_mentions
from lore_library.library_disk import DiskLibrary, raw_file
from lore_library.source_view import PageMap

LINE = "🍎苹果送给小林，苹果留在桌上。"


def test_compile_update_and_direct_lookup(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    raw = upload_source(client, library_id, "fruit.md", LINE + "\n")
    paths.append(raw)
    hits, errors = library_mentions(library, "苹果")
    assert not errors
    assert [(m.line, m.column, m.end_column) for m in hits] == [(1, 2, 4), (1, 9, 11)]
    ref = hits[0].source
    assert ref.library_id == library_id and ref.path == raw
    assert ref.version == library.source_versions()[raw]
    assert ref.content_sha256 == hashlib.sha256((LINE + "\n").encode()).hexdigest()
    assert all(m.source == ref and m.article is None for m in hits)

    reply = json.loads(write_reply(paths))
    reply["citations"][-1]["quote"] = LINE
    reply["aliases"] = ["苹果"]
    reply["relations"] = [
        {
            "subject": "苹果",
            "subject_type": "fruit",
            "verb": "given-to",
            "object": "小林",
            "object_type": "person",
            "evidence": ["k3"],
        }
    ]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    before = library.revision()
    original = library.read_bytes(raw)
    hits, errors = library_mentions(library)
    assert [(m.name, m.column, m.role, m.entity_type) for m in hits] == [
        ("苹果", 2, None, None),
        ("苹果", 9, None, None),
        ("小林", 6, "object", "person"),
    ]
    assert all(m.source == ref and m.citation == "k3" for m in hits)
    assert [(e.path, e.role, e.reason) for e in errors] == [(raw, "subject", "ambiguous_role")]
    assert library_mentions(library) == (hits, errors)
    assert library.revision() == before and library.read_bytes(raw) == original

    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"
    reply["citations"][-1]["quote"] = "苹果送给小林"
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id, "all").json()["published"]
    hits, errors = library_mentions(library)
    assert not errors
    assert [(m.role, m.column, m.entity_type) for m in hits] == [
        (None, 2, None),
        ("subject", 2, "fruit"),
        ("object", 6, "person"),
    ]
    restricted, failures = library_mentions(library, "苹果", approved={ref})
    assert [m.column for m in restricted] == [2, 9]
    assert all(m.article is None for m in restricted)
    assert any(e.reason == "not_approved" and e.path == paths[0] for e in failures)
    assert library.revision() > before and library.read_bytes(raw) == original
    assert library_mentions(library, "苹果", approved={replace(ref, version=ref.version + 1)})[0] == []
    assert library_mentions(library, "苹果", approved=set())[0] == []
    assert library_mentions(library, "苹果", approved={replace(ref, library_id="other")})[0] == []
    assert library_mentions(library, "苹果", approved={replace(ref, content_sha256="old")})[0] == []
    assert library_mentions(library, "苹果", approved={replace(ref, source_id="other")})[0] == []
    article = hits[0].article
    text = library.read_bytes(article).decode()
    library.apply({article: text.replace("苹果送给小林", "苹果送给小李").encode()}, "ingest", "bad quote")
    hits, errors = library_mentions(library, "苹果")
    assert all(m.article is None for m in hits)
    assert [(e.path, e.reason) for e in errors] == [(raw, "quote_not_found")]


def test_readded_source_requires_new_approval_and_new_compile_evidence(compiled, monkeypatch):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    raw = upload_source(client, library_id, "fruit.md", LINE + "\n")
    paths.append(raw)
    original = library.read_bytes(raw)
    reply = json.loads(write_reply(paths))
    reply["citations"][-1]["quote"] = "苹果送给小林"
    reply["aliases"] = ["苹果"]
    reply["relations"] = [
        {
            "subject": "苹果",
            "subject_type": "fruit",
            "verb": "given-to",
            "object": "小林",
            "object_type": "person",
            "evidence": ["k3"],
        }
    ]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    hits, errors = library_mentions(library)
    assert not errors and [m.role for m in hits] == [None, "subject", "object"]
    article, old = hits[0].article, hits[0].source
    assert old.version == 4
    approved = {
        hit.source
        for name in ("全职员工", "加班", "苹果")
        for hit in library_mentions(library, name)[0]
        if hit.article is None
    }

    library.apply({raw: None}, "ingest", "remove fruit")
    assert library.revision() == 6
    library.apply({raw: original}, "ingest", "add same fruit")
    (library.path / "inbox/other.txt").write_text("unrelated", encoding="utf-8")
    library.sync()
    assert library.revision() == 8
    assert library.source_versions()[raw] == 7
    assert not library_mentions(library, "苹果", approved=approved)[0]
    new = replace(old, version=7)
    approved.remove(old)
    approved.add(new)
    hits, errors = library_mentions(library, "苹果", approved=approved)
    assert [m.column for m in hits] == [2, 9]
    assert all(m.source == new and m.article is None for m in hits)
    assert [(e.path, e.reason) for e in errors] == [(article, "stale_article")]
    assert [item["path"] for item in survey(library)["flagged"]] == [article]

    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"
    reply["citations"][-1]["quote"] = "苹果送给小林，"
    model.replies = {"plan": json.dumps(plan), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    hits, errors = library_mentions(library, approved=approved)
    assert not errors and [m.role for m in hits] == [None, "subject", "object"]
    assert all(m.source == new for m in hits)
    for status in ("expired", "current"):
        data = frontmatter.replace(original.decode(), {"lore_status": status}).encode()
        library.apply({raw: data}, "ingest", status)
        assert library.source_versions()[raw] == 7
    assert library_mentions(library, approved=approved) == (hits, errors)
    versions = library.source_versions()
    monkeypatch.setattr(library, "source_versions", lambda *, at=None: versions if at is None else {})
    hits, errors = library_mentions(library, "苹果", approved=approved)
    assert [m.column for m in hits] == [2, 9]
    assert all(m.article is None for m in hits)
    assert [(e.path, e.reason) for e in errors] == [(article, "unverified_history")]


def test_ambiguous_quote_and_unverified_article_keep_only_direct_hits(compiled):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    quote = "苹果送给小林了"
    raw = upload_source(client, library_id, "fruit.md", quote * 2 + "\n")
    paths.append(raw)
    reply = json.loads(write_reply(paths))
    reply["citations"][-1]["quote"] = quote
    reply["aliases"] = ["苹果"]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    hits, errors = library_mentions(library, "苹果")
    assert [m.column for m in hits] == [1, 8]
    assert [(e.path, e.reason) for e in errors] == [(raw, "ambiguous_quote")]
    text = library.read_bytes(raw).decode()
    library.apply({raw: frontmatter.replace(text, {"lore_status": "expired"}).encode()}, "ingest", "expire")
    hits, errors = library_mentions(library, "苹果")
    assert not hits
    assert any(e.path == raw and e.reason == "not_current" for e in errors)


def test_verified_multiline_quote_cannot_guess_across_pages():
    body = "苹果送给\n小林了\n"
    pages = PageMap((1, 2), 2)
    source = RawSource("raw/articles/fruit.md", body, None, "current", page_of_line=pages.get)
    cite = Citation("k1", source.path, 1, 2, "苹果送给 小林了")
    assert check_citation(cite, source).ok
    assert _passage(source, cite) == (None, "cross_page")
    assert _passage(replace(source, page_of_line=None), cite) == (None, "quote_not_literal")


def test_same_bytes_in_two_libraries_do_not_share_approval(tmp_path):
    body = "MAIL AI 苹果苹果苹果\n"
    path, data = raw_file("notes.md", body.encode(), ingested=date(2026, 1, 1))
    with DiskLibrary.create(tmp_path / "a", name="a") as a, DiskLibrary.create(tmp_path / "b", name="b") as b:
        for library in (a, b):
            library.apply({path: data}, "upload", "synthetic source")
        before = b.revision()
        hits, errors = library_mentions(a, "苹果苹果")
        assert not errors
        assert [m.column for m in hits] == [9, 11]
        assert [m.column for m in library_mentions(a, "AI")[0]] == [6]
        assert library_mentions(b, "苹果苹果", approved={hits[0].source})[0] == []
        assert b.revision() == before and b.read_bytes(path) == data
        a.apply({path: data.replace(b"MAIL", b"POST")}, "ingest", "changed body")
        hits, errors = library_mentions(a, "苹果苹果")
        assert not hits
        assert [(e.path, e.reason) for e in errors] == [(path, "content_hash_mismatch")]


def test_raw_version_uses_literal_path_and_ignores_in_place_changes(tmp_path):
    with DiskLibrary.create(tmp_path / "notes", name="notes") as library:
        path = "raw/articles/2026-12-28-苹果.md"
        library.apply({path: "苹果\n".encode()}, "upload", "source")
        first = library.revision()
        library.apply({path: "苹果和梨\n".encode()}, "ingest", "edit")
        assert library.source_versions()[path] == first
        assert library_mentions(library, "苹果")[0][0].source.version == first


def test_normalized_overlapping_quotes_are_ambiguous():
    source = RawSource("raw/articles/fruit.md", "苹果苹果苹果**苹果**", None, "current")
    cite = Citation("k1", source.path, 1, 1, "苹果苹果苹果")
    assert check_citation(cite, source).ok
    assert _passage(source, cite) == (None, "ambiguous_quote")


@pytest.mark.parametrize("change", ["markup", "sync", "stale", "legacy", "same_digest"])
def test_compiled_evidence_requires_unique_quote_and_current_article(compiled, change):
    client, library_id, model, paths = compiled
    library = client.app.state.libraries.get(library_id)
    quote = "苹果送给小林了"
    body = quote + ("。**苹果**送给小林了" if change == "markup" else "")
    raw = upload_source(client, library_id, "fruit.md", body + "\n")
    paths.append(raw)
    reply = json.loads(write_reply(paths))
    reply["citations"][-1]["quote"] = quote
    reply["aliases"] = ["苹果"]
    reply["relations"] = [
        {
            "subject": "苹果",
            "subject_type": "fruit",
            "verb": "given-to",
            "object": "小林",
            "object_type": "person",
            "evidence": ["k3"],
        }
    ]
    model.replies = {"plan": plan_reply(paths), f"write:{SLUG}": json.dumps(reply)}
    assert generate(client, library_id).json()["published"]
    if change == "markup":
        hits, errors = library_mentions(library, "苹果")
        assert [m.column for m in hits if m.article is None] == [1, 11]
        assert [m for m in hits if m.article] == []
        assert [(e.path, e.reason) for e in errors] == [(raw, "ambiguous_quote")]
        return

    hits, errors = library_mentions(library)
    assert not errors and [m.role for m in hits] == [None, "subject", "object"]
    article = hits[0].article
    original_article = library.read_bytes(article)
    old = hits[0].source
    if change != "stale":
        if change == "legacy":
            text = library.read_bytes(raw).decode()
            library.apply(
                {raw: frontmatter.replace(text, {"lore_body_sha256": None}).encode()}, "ingest", "legacy"
            )
        changed = library.read_bytes(raw).decode().replace(quote, quote + "，前述内容是反例。")
        if change == "same_digest":
            digest = hashlib.sha256(frontmatter.split(changed)[1].encode()).hexdigest()
            changed = frontmatter.replace(changed, {"lore_body_sha256": digest})
        (library.path / raw).write_text(changed, encoding="utf-8")
        library.sync()
        assert library.read_bytes(article) == original_article
        assert not library_mentions(library, "苹果", approved={old})[0]
    else:
        text = library.read_bytes(article).decode()
        library.apply(
            {article: frontmatter.replace(text, {"lore_stale_sources": [raw]}).encode()}, "ingest", "stale"
        )
        assert [item["path"] for item in survey(library)["stale"]] == [article]
    hits, errors = library_mentions(library, "苹果")
    assert [m.column for m in hits if m.article is None] == [1]
    assert [m for m in hits if m.article] == []
    assert [(e.path, e.reason) for e in errors] == [(article, "stale_article")]
    if change != "stale":
        assert hits[0].source.version == old.version
        assert hits[0].source.content_sha256 != old.content_sha256
        assert [item["path"] for item in survey(library)["flagged"]] == [article]
    plan = json.loads(plan_reply(paths))
    plan["articles"][0]["action"] = "update"
    model.replies["plan"] = json.dumps(plan)
    if change != "stale":
        # An identical update is reported as published but does not change the article in Git.
        report = generate(client, library_id, "all").json()
        assert report["published"] and report["articles"][0]["path"] == article
        assert library.read_bytes(article) == original_article
        hits, errors = library_mentions(library, "苹果")
        assert [m.column for m in hits] == [1]
        assert [(e.path, e.reason) for e in errors] == [(article, "stale_article")]
        other = upload_source(client, library_id, "pear.md", "梨子产自南方果园。\n")
        other_plan = json.loads(plan_reply([other]))
        other_plan["articles"][0].update(slug="pear", title="梨子")
        other_plan["articles"].append(plan["articles"][0])
        other_reply = json.loads(
            one_article_reply(other, "梨子产自南方果园。", body="梨子产自南方果园。[^k1]")
        )
        other_reply.update(aliases=["梨子"], see_also=[{"slug": SLUG, "note": "苹果"}])
        model.replies = {
            "plan": json.dumps(other_plan),
            "write:pear": json.dumps(other_reply),
            f"write:{SLUG}": write_reply(paths, quote_ok=False),
            f"write:{SLUG}:repair": write_reply(paths, quote_ok=False),
        }
        report = generate(client, library_id).json()
        assert report["published"] and [a["slug"] for a in report["articles"]] == ["pear"]
        assert library.read_bytes(article) != original_article
        hits, errors = library_mentions(library, "苹果")
        assert [(m.name, m.article is None) for m in hits] == [("苹果", True), ("梨子", False)]
        assert [(e.path, e.reason) for e in errors] == [(article, "stale_article")]
        reply["citations"][-1]["quote"] = quote + "，前述内容是反例。"
        model.replies["plan"] = json.dumps(plan)
        model.replies[f"write:{SLUG}"] = json.dumps(reply)
    assert generate(client, library_id).json()["published"]
    hits, errors = library_mentions(library)
    assert not errors and [m.role for m in hits if m.article == article] == [None, "subject", "object"]
    if change != "stale":
        assert all(m.source.content_sha256 != old.content_sha256 for m in hits)
