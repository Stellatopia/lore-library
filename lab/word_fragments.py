"""Locator and original text list for one decoded Word body.

Pure transformation of decoded JSON data: no imports, no I/O, no mutation.
Any invalid shape yields None instead of raising. Only trusted synthetic
small Office documents are expected; this is not a file parser.
"""

_MAX_ITEMS = 100


def solve(x):
    """Return [locator, text] pairs for every nonblank text of a Word body.

    x is [paragraphs, tables]: paragraphs is a list of strings and tables a
    list of tables, each a nonempty list of rows, each row a nonempty list
    of strings. Rows may be ragged. Any other shape is invalid.

    Paragraphs come first with locator ['p', i], then tables in table, row,
    column order with locator ['cell', t, r, c]. Indexes are 1-based and
    count the original slots, blank ones included. Only strings that are not
    whitespace-only are emitted, with their exact original text; duplicates
    stay separate items and nothing is sorted, coerced or normalized.

    Returns None for an invalid shape, for zero emitted items, or for more
    than 100 emitted items.
    """
    if not isinstance(x, list) or len(x) != 2:
        return None
    paragraphs, tables = x
    if not isinstance(paragraphs, list) or not isinstance(tables, list):
        return None
    items = []
    for index, text in enumerate(paragraphs, 1):
        if not isinstance(text, str):
            return None
        if text.strip():
            items.append([["p", index], text])
            if len(items) > _MAX_ITEMS:
                return None
    for table_number, table in enumerate(tables, 1):
        if not isinstance(table, list) or not table:
            return None
        for row_number, row in enumerate(table, 1):
            if not isinstance(row, list) or not row:
                return None
            for column_number, text in enumerate(row, 1):
                if not isinstance(text, str):
                    return None
                if text.strip():
                    locator = ["cell", table_number, row_number, column_number]
                    items.append([locator, text])
                    if len(items) > _MAX_ITEMS:
                        return None
    if not items:
        return None
    return items
