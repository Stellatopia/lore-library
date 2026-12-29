"""#704: scoped alias preview."""

from html.parser import HTMLParser

import pytest
from network.test_scoped_alias_4 import (
    ALIAS,
    NAME,
    completed,  # noqa: F401
    snapshot,
)

from lore_library.page.alias_preview import CHECKBOX_NAME, alias_preview_html


class Parsed(HTMLParser):
    """The checkboxes and the text nodes of one fragment."""

    def __init__(self):
        super().__init__()
        self.tags = []
        self.boxes = []
        self.lines = []

    def handle_starttag(self, tag, attributes):
        self.tags.append(tag)
        if tag == "input" and dict(attributes).get("type") == "checkbox":
            box = dict(attributes)
            self.boxes.append((box.get("name"), box.get("value"), "checked" in box))

    def handle_data(self, data):
        self.lines.append(data)


def parse(html):
    parsed = Parsed()
    parsed.feed(html)
    return parsed.boxes, parsed.lines


def line_with(lines, needle):
    return next(line for line in lines if needle in line)


def describe(key, scope, object_name, reason="用户已确认两称呼同指一机构。"):
    return {key: dict(scope=scope, object=object_name, reason=reason)}


def test_real_synthetic_offer_renders_unticked_without_writes(completed):  # noqa: F811
    _, _, choices, a, b, c, _, _ = completed
    before = snapshot(a, b, c)
    visible = {
        **describe(a.wiki_id, "星河院资料库", NAME),
        **describe(b.wiki_id, "星河所档案库", ALIAS),
    }
    boxes, lines = parse(alias_preview_html(choices, visible))
    assert [value for _, value, _ in boxes] == [a.wiki_id, b.wiki_id]
    assert all(name == CHECKBOX_NAME and not ticked for name, _, ticked in boxes)
    a_item = line_with(lines, f"原称「{NAME}」")
    assert f"拟增称呼「{ALIAS}」" in a_item
    assert a_item.index(f"原称「{NAME}」") < a_item.index(f"拟增称呼「{ALIAS}」")
    b_item = line_with(lines, f"原称「{ALIAS}」")
    assert f"拟增称呼「{NAME}」" in b_item
    assert snapshot(a, b, c) == before


def test_library_and_network():
    boxes, lines = parse(alias_preview_html(choices, visible))
    assert boxes == [(CHECKBOX_NAME, "A", False), (CHECKBOX_NAME, net, False)]
    a_item = line_with(lines, "A 库")
    assert "保存后在本库按「星河所」也能查到「星河院」" in a_item
    net_item = line_with(lines, "知识网「跨库知识网」")
    assert f"「{NAME}」与「{ALIAS}」互为别名" in net_item
    assert "在本网内" in net_item
    assert "本次回答" in "".join(lines)


net = "network-only"
pair = (NAME, ALIAS)
choices = {"A": ALIAS, net: pair}
visible = {
    **describe("A", "A 库", NAME),
    **describe(net, "跨库知识网", "双方称呼", "独有依据"),
}


@pytest.mark.parametrize("drop", ["choice", "visible"])
def test_removed_choice_or_visibility_hides_target(drop):
    full = choices.copy()
    views = visible.copy()
    if drop == "choice":
        del full[net]
    else:
        del views[net]
    html = alias_preview_html(full, views)
    boxes, lines = parse(html)
    assert boxes == [(CHECKBOX_NAME, "A", False)]
    assert all(value not in html for value in (net, "跨库知识网", "独有依据", "双方称呼"))
    assert "A 库" in "".join(lines)
    assert alias_preview_html(choices, {}) == ""
    assert alias_preview_html({}, visible) == ""
    assert alias_preview_html({}, {}) == ""
    hidden = alias_preview_html({net: pair}, {net: dict(scope="N", object="", reason="r")})
    assert hidden == ""


def test_hostile_display_name_is_escaped_and_single_box(completed):  # noqa: F811
    _, _, _, a, b, c, _, _ = completed
    name = '他说"<好>&了"'
    before = snapshot(a, b, c)
    scope = '网"络<网&>'
    html = alias_preview_html({a.wiki_id: ALIAS, net: pair}, describe(a.wiki_id, scope, name))
    parsed = Parsed()
    parsed.feed(html)
    assert parsed.tags == ["section", "h2", "ul", "li", "label", "input", "p"]
    assert scope in "".join(parsed.lines)
    assert net not in html
    ((box_name, value, ticked),) = parse(html)[0]
    assert (box_name, value, ticked) == (CHECKBOX_NAME, a.wiki_id, False)
    assert name in line_with(parse(html)[1], name)
    assert html.count("<input") == 1 and "保存别名" in html
    assert snapshot(a, b, c) == before
