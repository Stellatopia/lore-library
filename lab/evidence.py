"""Select the first verified reference that supports the caller's question."""

_REFERENCE_FIELDS = (
    ("library_id", str),
    ("source_id", str),
    ("version", int),
    ("content_sha256", str),
    ("start_line", int),
    ("end_line", int),
)


def choose_ref(library_id, hit, page_refs, resolve, supports):
    """Try the hit's references first, then the Wiki page's references in order."""
    for references in (hit.get("source_refs", ()), page_refs):
        for ref in references:
            if not isinstance(ref, dict) or ref.get("library_id") != library_id:
                continue
            if any(type(ref.get(field)) is not kind for field, kind in _REFERENCE_FIELDS):
                continue
            result = resolve(ref)
            if not isinstance(result, dict) or result.get("status") != "resolved":
                continue
            if result.get("content_hash_verified") is not True:
                continue
            if any(
                type(result.get(field)) is not kind or result[field] != ref[field]
                for field, kind in _REFERENCE_FIELDS
            ):
                continue
            text = result.get("text")
            if isinstance(text, str) and supports(text) is True:
                return ref
    return None
