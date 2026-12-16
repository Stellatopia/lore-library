"""Page path: fall back from a hit's own refs to the refs cited on its page."""

from evidence import choose_ref
from reliability import valid

from lore_library.knowledge import wiki


def answer(library_id, hit, read, meta, resolve, supports):
    f22 = resolve

    def resolve(ref):
        return f22(ref) if valid(ref) else None

    # Snippet path: the hit's own refs only (no page refs yet).
    ref = choose_ref(library_id, hit, [], resolve, supports)
    if ref is not None:
        return {"path": "snippet", "reference": ref}

    # Page path: read the page only when the snippet path found nothing.
    filename = hit["document"]["filename"]
    if not wiki.FILENAME.fullmatch(filename):
        return {"path": "insufficient", "reference": None}

    def check(source_id, start, end):
        info = meta.get(source_id)
        if info is None:
            return {}  # unknown source: scan still decorates it; dropped below
        return {
            "library_id": library_id,
            "source_id": source_id,
            "version": info["version"],
            "content_sha256": info["sha256"],
            "start_line": start,
            "end_line": end,
        }

    scanned = wiki.scan(read(library_id, filename), check)
    page_refs = [
        {k: v for k, v in r.items() if k not in ("wiki_line", "citation")}
        for r in scanned
        if "source_id" in r
    ]
    ref = choose_ref(library_id, {}, page_refs, resolve, supports)
    if ref is None:
        return {"path": "insufficient", "reference": None}
    return {"path": "page", "reference": ref}
