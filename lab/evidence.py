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


def venue_number(question, text):
    import re

    fact = re.fullmatch(r"(.+?)的场地编号是 ([A-Z][0-9]+)。", text)
    if fact and question == fact[1] + "在哪个场地？":
        return fact[2]
    return None


def locate(question, library, docs, hits, page):
    """Resolve a single-line claim from immutable originals keyed by source UUID."""

    def resolve(ref):
        doc = docs.get(ref["source_id"])
        line = ref["start_line"]
        if not doc or not 1 <= line <= len(doc.text.splitlines()):
            return None
        return dict(
            doc.ref(line), status="resolved", content_hash_verified=True, text=doc.text.splitlines()[line - 1]
        )

    for path, refs in [("snippet", hits), ("page", page)]:
        ref = choose_ref(library, {}, refs, resolve, lambda text: venue_number(question, text) is not None)
        if ref:
            return path, venue_number(question, resolve(ref)["text"]), ref
    return "insufficient", None, None
