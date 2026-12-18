"""Page path: fall back from a hit's own refs to the refs cited on its page."""

from evidence import _REFERENCE_FIELDS, choose_ref, rule_pair
from impact_entry import solve as impact
from membership import day
from reliability import valid

from lore_library.knowledge import wiki


def answer(library_id, hit, read, meta, resolve, supports, *, as_of=None, rule_case=None):
    """Answer from the hit's own references, or from those cited on its whole page.

    With ``as_of``, a day as ``YYYY-MM-DD``, both paths are under the same restriction: a
    reference is used only when the resolving side says its original covers that day. The day is
    checked first, so a day that is not a real one is refused before any page is read. Without
    ``as_of`` nothing changes.
    """
    if as_of is not None:
        day(as_of)
    events = []

    def checked(ref):
        if not valid(ref):
            return None
        result = resolve(ref)
        if isinstance(result, dict) and result.get("status") in ("removed", "excluded", "unavailable"):
            identified = all(
                type(result.get(k)) is kind and result[k] == ref[k] for k, kind in _REFERENCE_FIELDS
            )
            events.append(
                dict(
                    status=result["status"], same_scope=ref["library_id"] == library_id, identified=identified
                )
            )
        return result

    def insufficient():
        return impact({"events": events})

    # A complete but unusable pair must never fall back to an unrelated citation.
    if rule_case is None or rule_pair(library_id, hit, [], rule_case, as_of):
        ref = choose_ref(library_id, hit, [], checked, supports, as_of=as_of, rule_case=rule_case)
        if ref is not None:
            return {"path": "snippet", "reference": ref}
        if rule_case is not None:
            return insufficient()

    # Page path: read the page only when the snippet path found nothing.
    filename = hit["document"]["filename"]
    if not wiki.FILENAME.fullmatch(filename):
        return insufficient()

    page_refs = page_references(library_id, filename, read, meta)
    ref = choose_ref(
        library_id,
        hit if rule_case is not None else {},
        page_refs,
        checked,
        supports,
        as_of=as_of,
        rule_case=rule_case,
    )
    if ref is None:
        return insufficient()
    return {"path": "page", "reference": ref}


def page_references(library_id, filename, read, meta):
    """Read only a matched Wiki page and reconstruct citations from current source metadata."""
    if not wiki.FILENAME.fullmatch(filename):
        return []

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
    return [
        {k: v for k, v in r.items() if k not in ("wiki_line", "citation")}
        for r in scanned
        if "source_id" in r
    ]
