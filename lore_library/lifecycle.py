"""Explicit non-behavior seams for the LL #50 personal lifecycle agreed slices.

Every seam rejects with NotImplementedError: personal lifecycle is an unapproved increment
awaiting formal CP1/CP2 review. These seams allow the executable candidate baseline to fail
meaningfully on named lifecycle invariants rather than on missing-module imports.
"""


def compute_wiki_manifest(articles):
    """Return canonical manifest_sha256 (or None for empty Wiki), aligned with PR #49 snapshot digest."""
    raise NotImplementedError("personal lifecycle is not implemented")


def derive_freshness(*, has_wiki, corpus_revision, generation_corpus_revision):
    """Return closed freshness enum: 'no_wiki' | 'current' | 'possibly_stale' | 'unknown'."""
    raise NotImplementedError("personal lifecycle is not implemented")


def validate_wiki_mutation_precondition(if_match, current_revision, *, is_delete=False):
    """Validate strong ETag If-Match against current knowledge_revision (allows '0' on first PUT)."""
    raise NotImplementedError("personal lifecycle is not implemented")


def verify_qmd_index_inventory(
    *,
    collection_name,
    articles,
    indexed_uris,
    materialized_digests,
    stored_manifest,
):
    """Verify exact QMD collection filename set, materialized file digests, and manifest equality."""
    raise NotImplementedError("personal lifecycle is not implemented")
