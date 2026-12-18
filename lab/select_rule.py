"""Rule selection for one query date against general and exception windows."""

from effective_dates import in_window, parse_date, parse_window


def solve(x):
    """Return 'none', 'A', 'B', 'clarify' or 'invalid' for one JSON input.

    Invalid dates or windows on either source take precedence over every other
    outcome; only calendar dates bound effectiveness.
    """
    try:
        at = parse_date(x["at"])
        general = parse_window(x.get("general"))
        exception = parse_window(x.get("exception"))
    except ValueError:
        return "invalid"
    if not in_window(general, at):
        return "none"
    if x["withdrawn"] or not in_window(exception, at):
        return "A"
    if x["condition"] is None:
        return "clarify"
    return "B" if x["condition"] else "A"
