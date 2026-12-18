"""Single page-claim validation: [1-based page, extracted text] against original pages.

Page strings are opaque data: they are only compared, never parsed, and any
script or instruction inside them is ignored.
"""


def valid_page(page, page_count):
    """True when page is an integer in 1..page_count; bool and float are rejected."""
    return isinstance(page, int) and not isinstance(page, bool) and 1 <= page <= page_count


def check(pages, page, text):
    """Validate one claim against the ordered, nonempty list of page strings.

    Returns 'invalid' when the page is not an in-range integer or the text is
    not a string, 'mismatch' when the text differs from its original page in
    any character (units, whitespace, case), else 'match'.
    """
    if not isinstance(text, str) or not valid_page(page, len(pages)):
        return "invalid"
    if text != pages[page - 1]:
        return "mismatch"
    return "match"
