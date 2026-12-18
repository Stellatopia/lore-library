"""Whole-document check: every original page is claimed once with unchanged text."""

import page_match


def solve(x):
    """Return 'invalid', 'mismatch', 'incomplete' or 'verified' for x = [pages, claims].

    Precedence is strict: invalid > mismatch > incomplete. 'invalid' covers bad
    shape (pages not a nonempty list of strings, a claim not a [page, text]
    pair, a non-integer or out-of-bounds page, non-string text) and any
    repeated page. 'mismatch' when any claimed text differs from its page;
    'incomplete' when some page is not claimed. Text is compared exactly,
    never normalized.
    """
    if not isinstance(x, list) or len(x) != 2:
        return "invalid"
    pages, claims = x
    if not isinstance(pages, list) or not pages:
        return "invalid"
    if not all(isinstance(page, str) for page in pages):
        return "invalid"
    if not isinstance(claims, list):
        return "invalid"
    claimed = set()
    mismatch = False
    for claim in claims:
        if not isinstance(claim, list) or len(claim) != 2:
            return "invalid"
        page, text = claim
        status = page_match.check(pages, page, text)
        if status == "invalid" or page in claimed:
            return "invalid"
        claimed.add(page)
        mismatch = mismatch or status == "mismatch"
    if mismatch:
        return "mismatch"
    if len(claimed) < len(pages):
        return "incomplete"
    return "verified"
