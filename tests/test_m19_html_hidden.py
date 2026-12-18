"""MAC-DAY-1218 M19 (LL #63): a fragment that a page would not show is not evidence.

Lead measured ``bad`` inside ``<template><b>bad</b></template>`` and ``hidden`` inside
``<div hidden>hidden</div>`` accepted as visible, verified evidence. Bytes only; no browser.
"""

import pytest

from lore_library.locate import NotLocated, accept_parsed, digest, html_fragments, locate

RATE = "Rate 12.5%."
AFTER = b"\n<p>Rate 12.5%.</p>\n"


def shown(original):
    return "\n".join(item["text"].strip() for item in html_fragments(original))


def verdict(original, fragment):
    return accept_parsed(
        original,
        declared_sha256=digest(original),
        locator={"kind": "html", "fragment": fragment},
        claimed_text=fragment,
    )


def hidden(original, fragment):
    """The fragment is not visible, is not located, and is not verified."""
    assert fragment not in shown(original)
    with pytest.raises(NotLocated, match="^not_found$"):
        locate(original, {"kind": "html", "fragment": fragment})
    assert verdict(original, fragment) == {"verified": False, "reason": "not_found"}


def visible(original, fragment, line):
    assert fragment in shown(original)
    found = locate(original, {"kind": "html", "fragment": fragment})
    assert (found["start_line"], found["end_line"], found["text"]) == (line, line, fragment)
    assert verdict(original, fragment) == {"verified": True, "source_sha256": digest(original)} | found


def test_the_two_cases_lead_measured():
    hidden(b"<template><b>bad</b></template>\n", "bad")
    hidden(b"<div hidden>hidden</div>\n", "hidden")
    hidden(b"<p>Rate 12.5%.</p><template><b>bad</b></template>\n", "bad")
    hidden(b"<div hidden>hidden</div><p>Rate 12.5%.</p>\n", "hidden")


@pytest.mark.parametrize(
    "open",
    [
        b'<div hidden="">',
        b'<div hidden="false">',
        b'<div hidden="FALSE">',
        b'<div hidden="until-found">',
        b"<div hidden>",
        b"<DIV HIDDEN>",
        b'<Div Hidden="false">',
        b'<div class="x" hidden data-y="1">',
        b"<template>",
        b"<TEMPLATE>",
        b"<Template>",
        b"<section hidden>",
        b"<span hidden>",
    ],
)
def test_a_hidden_attribute_in_any_form_or_case_and_a_template_hide_their_subtree(open):
    name = open[1:].split()[0].decode().lower()
    original = open + b"secret</" + name.encode() + b">" + AFTER
    hidden(original, "secret")
    visible(original, RATE, 2)


def test_script_and_style_are_still_excluded():
    original = b"<style>body { color: red }</style>\n<script>var secret = 1;</script>\n<p>Rate 12.5%.</p>\n"
    for fragment in ("color: red", "secret", "var"):
        hidden(original, fragment)
    visible(original, RATE, 3)


@pytest.mark.parametrize(
    "inside",
    [
        b"<b>x</b>",  # a child element closed inside
        b"<b>x",  # a child element left open
        b"<input>",  # a void element
        b"<img src='x' hidden>",  # a void element with the attribute
        b"<br/>",  # self-closing
        b"<span hidden>y</span>",  # a hidden child, closed
        b"<!-- comment -->",
        b"",
    ],
)
def test_a_child_a_void_element_or_a_comment_does_not_close_the_outer_element(inside):
    original = b"<template>" + inside + b"secret</template>" + AFTER
    hidden(original, "secret")
    visible(original, RATE, 2)


def test_a_void_element_with_the_attribute_hides_nothing_after_it():
    visible(b"<input hidden>" + AFTER, RATE, 2)
    visible(b"<img hidden><br hidden><hr hidden />after", "after", 1)


@pytest.mark.parametrize(
    "nested",
    [
        b"<template>alpha-secret<template>bravo-secret</template>charlie-secret</template>",
        b"<div hidden>alpha-secret<div hidden>bravo-secret</div>charlie-secret</div>",
        b"<template>alpha-secret<div hidden>bravo-secret</div>charlie-secret</template>",
        b"<div hidden>alpha-secret<template>bravo-secret</template>charlie-secret</div>",
    ],
)
def test_the_same_name_nested(nested):
    original = nested + b"<p>Rate 12.5%.</p>"
    for fragment in ("alpha-secret", "bravo-secret", "charlie-secret"):
        hidden(original, fragment)
    visible(original, RATE, 1)


@pytest.mark.parametrize(
    "original",
    [
        b"<template>secret\n<p>Rate 12.5%.</p>",
        b"<div hidden>secret<p>more</div>",
        b"<div hidden><span>secret<p>more",
        b"<template>secret<b>",
    ],
)
def test_an_outer_element_that_is_left_open_hides_to_the_end(original):
    assert html_fragments(original) == []
    for fragment in ("secret", "more", "Rate"):
        hidden(original, fragment)


def test_what_follows_the_closing_tag_is_shown_even_when_a_child_is_left_open():
    original = b"<div hidden><p>secret</div>" + AFTER
    hidden(original, "secret")
    visible(original, RATE, 2)
    original = b"<template><b>secret</template>" + AFTER
    hidden(original, "secret")
    visible(original, RATE, 2)


def test_an_end_tag_that_matches_nothing_open_ends_nothing():
    original = b"</div></template><div hidden>secret</p></span></div><p>Rate 12.5%.</p>"
    hidden(original, "secret")
    visible(original, RATE, 1)


def test_a_shown_element_around_a_hidden_one():
    original = b"<div><span hidden>secret</span>shown</div>after\n"
    hidden(original, "secret")
    visible(original, "shown", 1)
    visible(original, "after", 1)


def test_comments_do_not_open_or_close_anything():
    visible(b"<!-- <template> -->" + AFTER, RATE, 2)
    visible(b"<!-- <div hidden> -->" + AFTER, RATE, 2)
    original = b"<template><!-- </template> --><b>secret</b></template>" + AFTER
    hidden(original, "secret")
    visible(original, RATE, 2)


def test_lines_are_counted_after_a_hidden_element_that_spans_lines():
    original = (
        b"<html><body>\n<div hidden>\nsecret on its own line\n</div>\n"
        b"<p>Tax rate: 12.5%.</p>\n</body></html>\n"
    )
    hidden(original, "secret on its own line")
    visible(original, "Tax rate: 12.5%.", 5)


def test_the_same_text_once_hidden_and_once_shown_is_located_once():
    visible(b"<template>Rate 12.5%.</template>" + AFTER, RATE, 2)
    original = b"<div hidden>Rate 12.5%.</div><p>Rate 12.5%.</p><span hidden>Rate 12.5%.</span>"
    visible(original, RATE, 1)
    twice = b"<p>Rate 12.5%.</p><p>Rate 12.5%.</p>"
    with pytest.raises(NotLocated, match="^ambiguous$"):  # the rule for two shown occurrences
        locate(twice, {"kind": "html", "fragment": RATE})


def test_entity_mapping_and_the_other_refusals_are_unchanged():
    page = b"<div hidden>x</div>"
    with pytest.raises(NotLocated, match="^entity_mapping$"):
        locate(page + b"<p>A &amp; B</p>", {"kind": "html", "fragment": "A & B"})
    with pytest.raises(NotLocated, match="^spans_lines$"):
        locate(page + b"<p>Revenue\nwas</p>", {"kind": "html", "fragment": "Revenue\nwas"})
    with pytest.raises(NotLocated, match="^not_found$"):
        locate(b"<div hidden>secret</div>", {"kind": "html", "fragment": "secret"})
    with pytest.raises(NotLocated, match="^invalid_fragment$"):
        locate(page, {"kind": "html", "fragment": "  "})


@pytest.mark.parametrize(
    "malformed",
    [
        b"<div hidden<>secret",  # HTMLParser reads the attribute as "hidden<"
        b"<div hidden'>secret",
        b'<div hidden">secret',
        b"<template/>secret",  # in HTML a self-closing template is an open template
        b"<div hidden/>secret",
    ],
)
def test_malformed_markup_that_a_browser_hides_is_hidden_too(malformed):
    hidden(malformed, "secret")
    hidden(malformed + AFTER, RATE)


def test_a_self_closing_hidden_element_ends_at_its_end_tag():
    original = b"<div hidden/>secret</div>" + AFTER
    hidden(original, "secret")
    visible(original, RATE, 2)


def test_another_attribute_whose_name_begins_with_hidden_is_not_hidden():
    original = b'<div hidden-note="x">named</div><p>Rate 12.5%.</p>'
    visible(original, "named", 1)
    visible(original, RATE, 1)


def test_what_this_parser_does_not_decide():
    """Limits, pinned so that they are known and not met later as surprises."""
    # Only the markup is read. Styles, ARIA attributes and class names are not interpreted.
    styled = (
        b'<div style="display:none">styled</div>'
        b'<div aria-hidden="true">aria</div>'
        b'<div class="hidden">named</div>\n'
    )
    for fragment in ("styled", "aria", "named"):
        assert fragment in shown(styled)
    # A tag that is never finished is not a tag to HTMLParser: it takes everything after it
    # for part of the tag and shows none of it. Nothing there can be verified either.
    for unfinished in (b"<p hidden", b"<div hidden secret\n<p>Rate 12.5%.</p>", b"<bolder text"):
        assert shown(unfinished) == ""
        hidden(unfinished, RATE)
