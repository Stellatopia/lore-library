"""Personal knowledge lifecycle (LL #50 B1): canonical Wiki state, preconditions and index verification.

Pure functions shared by the served lifecycle routes, the Wiki change set and the QMD adapter.
KnowledgeState is identified by a canonical decimal strong ETag: ``"<knowledge_revision>"`` where
revision 0 is the empty Wiki. Source lifecycle preconditions use the same grammar without zero.
"""

import hashlib
import json
import re

from lore_library.problems import Problem

STRONG_ETAG = re.compile(r'"(0|[1-9][0-9]*)"')


def compute_wiki_manifest(articles):
    """Return canonical manifest_sha256 (or None for empty Wiki), aligned with PR #49 snapshot digest."""
    if not articles:
        return None
    entries = sorted(
        (
            {
                "filename": item["filename"],
                "sha256": hashlib.sha256(item["content"].encode("utf-8")).hexdigest(),
            }
            for item in articles
        ),
        key=lambda entry: entry["filename"],
    )
    payload = json.dumps(entries, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def derive_freshness(*, has_wiki, corpus_revision, generation_corpus_revision):
    """Return closed freshness enum: 'no_wiki' | 'current' | 'possibly_stale' | 'unknown'."""
    if not has_wiki:
        return "no_wiki"
    if generation_corpus_revision is None:
        return "unknown"  # a Wiki published before lifecycle tracking: its corpus revision is never invented
    return "current" if generation_corpus_revision == corpus_revision else "possibly_stale"


def _strong_etag(value, *, zero):
    match = STRONG_ETAG.fullmatch(value) if isinstance(value, str) else None
    if match is None or (match.group(1) == "0" and not zero):
        raise Problem("invalid-input")
    return int(match.group(1))


def _precondition(if_match, current_revision, *, zero):
    if if_match is None:
        raise Problem("missing-precondition")
    revision = _strong_etag(if_match, zero=zero)
    if revision != current_revision:
        raise Problem("stale-revision")
    return revision


def validate_wiki_mutation_precondition(if_match, current_revision, *, is_delete=False):
    """Validate strong ETag If-Match against current knowledge_revision (allows '0' on first PUT).

    Returns the matched revision. A missing precondition is 428, a weak, unquoted or non-canonical
    tag is 422, a stale one 412. Removal never accepts revision 0: an empty Wiki has no article.
    """
    return _precondition(if_match, current_revision, zero=not is_delete)


def validate_source_precondition(if_match, current_revision):
    """Validate the If-Match of a source lifecycle mutation (a positive strong ETag of its revision)."""
    return _precondition(if_match, current_revision, zero=False)


def verify_qmd_index_inventory(
    *,
    collection_name,
    articles,
    indexed_uris,
    materialized_digests,
    stored_manifest,
):
    """Verify exact QMD collection filename set, materialized file digests, and manifest equality.

    The index is current only when QMD lists exactly the committed articles (same names, same
    count), the files it indexed on disk carry the committed bytes and the published marker is that
    same manifest. An empty Wiki is never current.
    """
    if not articles:
        return False
    expected = {
        item["filename"]: hashlib.sha256(item["content"].encode("utf-8")).hexdigest() for item in articles
    }
    if stored_manifest != expected or materialized_digests != expected:
        return False
    prefix = f"qmd://{collection_name}/"
    return sorted(indexed_uris) == sorted(prefix + filename for filename in expected)
