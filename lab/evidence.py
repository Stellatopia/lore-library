"""Select the first verified reference that supports the caller's question."""

from membership import DATE_FIELDS, day

_REFERENCE_FIELDS = (
    ("library_id", str),
    ("source_id", str),
    ("version", int),
    ("content_sha256", str),
    ("start_line", int),
    ("end_line", int),
)
_BOUNDS = ("valid_from", "valid_until")


def dates_on(result, as_of):
    """The four dates a resolved reference carries, when they cover the day of the question.

    Only what the resolving side returned is read. ``valid_from`` and ``valid_until`` must both be
    there, ``None`` meaning that bound is unknown. Returns ``None`` when the reference cannot be
    used on that day: a date is damaged, a bound is missing, the bounds are the wrong way round or
    equal, or the day lies outside them. The bounds are left closed and right open, as for an
    original's own dates.
    """
    dates = {}
    for name in DATE_FIELDS:
        if name not in result:
            if name in _BOUNDS:
                return None
            dates[name] = None  # publication and ingestion may be absent: unknown
            continue
        value = result[name]
        if value is None:
            dates[name] = None
            continue
        try:
            day(value)
        except ValueError:
            return None  # a damaged date is not guessed at
        dates[name] = value
    if (
        dates["valid_from"] is not None
        and dates["valid_until"] is not None
        and day(dates["valid_from"]) >= day(dates["valid_until"])
    ):
        return None
    asked = day(as_of)
    if dates["valid_from"] is not None and asked < day(dates["valid_from"]):
        return None
    if dates["valid_until"] is not None and asked >= day(dates["valid_until"]):
        return None
    return dates


def rule_pair(library_id, hit, page_refs, rule_case, as_of):
    """Bind roles by explicit source ID. Ambiguous lines never choose by rank."""
    if type(rule_case) is not dict or set(rule_case) != {"general_id", "exception_id", "condition"}:
        raise ValueError("expected both source IDs and condition")
    day(as_of)
    if rule_case["condition"] is not None and type(rule_case["condition"]) is not bool:
        raise ValueError("invalid condition")
    ids = rule_case["general_id"], rule_case["exception_id"]
    if not all(type(key) is str and key.strip() for key in ids) or ids[0] == ids[1]:
        raise ValueError("distinct rule sources required")
    pair = {}
    for ref in (*hit.get("source_refs", ()), *page_refs):
        if not isinstance(ref, dict) or ref.get("library_id") != library_id:
            continue
        key = ref.get("source_id")
        if key not in ids:
            continue
        if any(type(ref.get(field)) is not kind for field, kind in _REFERENCE_FIELDS):
            return None
        identity = {field: ref[field] for field, _ in _REFERENCE_FIELDS}
        if pair.setdefault(key, identity) != identity:
            return None
    return tuple(pair[key] for key in ids) if len(pair) == 2 else None


def choose_ref(library_id, hit, page_refs, resolve, supports, *, as_of=None, rule_case=None):
    """Try the hit's references first, then the Wiki page's references in order.

    With ``as_of``, a day as ``YYYY-MM-DD``, a reference is chosen only when the resolving side
    says its original's stated validity covers that day. Dates written on the hit or on the page
    are not read. A reference that cannot be used on that day is passed over and the next one is
    tried. What is returned then holds the reference's six identity fields and the four dates the
    resolving side gave, and nothing else. Without ``as_of`` nothing changes: the reference
    itself is returned, as before.
    """
    if rule_case is not None:
        from rule_answer import decide

        pair = rule_pair(library_id, hit, page_refs, rule_case, as_of)
        if pair is None:
            return None
        return decide(library_id, *pair, resolve, supports, as_of=as_of, condition=rule_case["condition"])[
            "reference"
        ]
    if as_of is not None:
        day(as_of)  # refused here, before anything is resolved or read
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
            dates = None if as_of is None else dates_on(result, as_of)
            if as_of is not None and dates is None:
                continue
            text = result.get("text")
            if isinstance(text, str) and supports(text) is True:
                if as_of is None:
                    return ref
                return {field: ref[field] for field, _kind in _REFERENCE_FIELDS} | dates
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
