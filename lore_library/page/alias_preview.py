"""Pure rendering of the scoped alias save preview (#704, embedded in #655).

Input is one completed offer's ``choices`` — target ID to the proposed alias, a string for a
library or a pair of names for a network — plus caller-supplied, ID-aligned descriptions of the
targets that are currently visible. Only targets present on both sides with complete information
are rendered. Every value is escaped; nothing is saved, submitted or authorized here: the outer
form, credentials and current authorization belong to the caller, and leaving every box unticked
keeps the answer's pairing for this use only.
"""

from lore_library.page.render import escape

CHECKBOX_NAME = "alias_targets"


def _texts(view):
    """The three caller-supplied description fields, or None when any is missing or blank."""
    if not isinstance(view, dict):
        return None
    fields = tuple(view.get(key) for key in ("scope", "object", "reason"))
    return fields if all(isinstance(field, str) and field.strip() for field in fields) else None


def _item(key, alias, fields):
    """One rendered option, or None when ``alias`` is not a well-formed library or network value."""
    scope, object_name, reason = fields
    if isinstance(alias, str) and alias.strip():
        text = (
            f"保存到个人库「{scope}」：原称「{object_name}」→ 拟增称呼「{alias}」。"
            f"保存后在本库按「{alias}」也能查到「{object_name}」的记录。依据：{reason}"
        )
    elif (
        isinstance(alias, tuple)
        and len(alias) == 2
        and all(isinstance(name, str) and name.strip() for name in alias)
    ):
        left, right = alias
        text = (
            f"保存到知识网「{scope}」：对象「{object_name}」，「{left}」与「{right}」互为别名，"
            f"在本网内按任一称呼都能查到对方的记录。依据：{reason}"
        )
    else:
        return None
    checkbox = f'<input type="checkbox" name="{CHECKBOX_NAME}" value="{escape(key)}">'
    return f'<li class="alias-save-option"><label>{checkbox}{escape(text)}</label></li>'


def alias_preview_html(choices, visible):
    """The save preview as HTML, empty when no target can be shown.

    ``choices`` maps target ID to the proposed alias (library: string, network: name pair);
    ``visible`` maps target ID to ``dict(scope=…, object=…, reason=…)``. Every rendered box
    starts unticked; its value is only the corresponding target key.
    """
    items = []
    for key, alias in (choices or {}).items():
        fields = _texts((visible or {}).get(key))
        if fields is None:
            continue
        rendered = _item(key, alias, fields)
        if rendered is not None:
            items.append(rendered)
    if not items:
        return ""
    return (
        '<section class="alias-save-preview">'
        "<h2>保存别名</h2>"
        '<ul class="alias-save-options">\n' + "\n".join(items) + "\n</ul>"
        '<p class="alias-save-note">不勾选任何项时不保存：以上对应只在本次回答中保留，'
        "不写入任何库或知识网。</p></section>"
    )
