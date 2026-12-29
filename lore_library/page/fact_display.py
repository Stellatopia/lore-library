"""Standalone HTML for current, verified #636 evidence. No storage or question routing."""

from lore_library.page.views import _link, escape, view_url


def _side(edge, location):
    row = edge["properties"]
    period = row.get("qualifiers", {}).get("period") or "时期未记录"
    links = []
    for ref in row["evidence"]:
        start, end = ref["start_line"], ref["end_line"]
        href = location(ref) if location else view_url(ref["library_id"], ref["path"], start=start, end=end)
        links.append(_link(ref["quote"], href))
    return f"<li>{escape(period)} {' '.join(links)}</li>"


def fact_display(edges, comparisons, *, answer="", related=True, location=None):
    """Use only current edges for the requested subject and relation and their compare_facts output.

    For related answers, show the evidence itself. A draft can still contain a withdrawn
    claim even when the latest snapshot has no pair left to compare.
    """
    if not related:
        return escape(answer)

    sections = []
    for pair in comparisons:
        if pair["status"] not in ("potential-conflict", "pending"):
            continue
        left, right = pair["left"], pair["right"]
        row = left["properties"]
        label = "可能冲突" if pair["status"] == "potential-conflict" else "待核实"
        sections.append(
            f"<section><p>{escape(row['subject']['name'])} {escape(row['verb'])} "
            f"{label}，证据不足以确定结论（{escape(pair['reason'])}）</p>"
            f"<ul>{_side(left, location)}{_side(right, location)}</ul></section>"
        )
    if sections:
        return "".join(sections)
    if not edges:
        return "<p>证据不足</p>"
    return "<p>当前证据</p><ul>" + "".join(_side(edge, location) for edge in edges) + "</ul>"
