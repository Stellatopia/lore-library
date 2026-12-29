"""The trusted host resolves one PageAliases per owner, independently of form fields."""

from contextvars import ContextVar

from lore_library.network.alias_saves import AliasSaves
from lore_library.network.query_confirmation import PendingPairs
from lore_library.page.alias_preview import CHECKBOX_NAME, alias_preview_html
from lore_library.page.render import escape

_offers = ContextVar("page_alias_offers", default=None)


class PageAliases(AliasSaves):
    def __init__(self, libraries, *, visible, **policy):
        self.visible = visible
        super().__init__(libraries, offer=self._capture, **policy)

    def _capture(self, ref, choices):
        offers = _offers.get()
        if offers is not None:
            offers.append(ref)

    def preview(self, ref):
        choices = self.choices(ref)
        visible = self.visible()
        fragment = alias_preview_html(choices, visible)
        if not fragment:
            return ""
        return (
            '<form method="post" action="/page/aliases">'
            f'<input type="hidden" name="ref" value="{escape(ref)}">'
            f'{fragment}<button type="submit">保存所选</button></form>'
        )

    def submit(self, ref, keys):
        choices = self.choices(ref, keys)
        visible = self.visible()
        if not keys or len(keys) != len(set(keys)):
            return ""
        selected = {
            key: choices[key]
            for key in keys
            if key in choices and alias_preview_html({key: choices[key]}, visible)
        }
        results = self.save(ref, selected)
        if not results:
            return ""
        current = self.choices(ref)
        visible = self.visible()
        parts = ["<p>目标不可用</p>"] if len(selected) != len(keys) else []
        for key, result in results.items():
            if (
                result == "denied"
                or key not in current
                or not alias_preview_html({key: current[key]}, visible)
            ):
                parts.append("<p>目标不可用</p>")
                continue
            label = escape(visible[key]["scope"])
            if result in ("saved", "exists"):
                path = (
                    f"libraries/{escape(key)}/entities"
                    if isinstance(current[key], str)
                    else f"networks/{escape(key)}"
                )
                parts.append(f'<p>{label} · 已保存 <a href="/page/{path}">管理</a></p>')
            else:
                parts.append(
                    f'<form method="post" action="/page/aliases">{label} · 保存失败'
                    f'<input type="hidden" name="ref" value="{escape(ref)}">'
                    f'<button name="{CHECKBOX_NAME}" value="{escape(key)}">重试</button></form>'
                )
        return "".join(parts)


def owner(request):
    resolve = getattr(request.app.state, "alias_owner", None)
    return resolve(request) if resolve else None


def bind_pending(request):
    if getattr(request.app.state, "alias_owner", None) is not None:
        # An unresolved session must never inherit another session's confirmation.
        request.state.page_pending = owner(request) or PendingPairs()


async def ask(request, values, run):
    if not hasattr(request.state, "page_pending"):
        return await run(request, values), []
    offers = []
    token = _offers.set(offers)
    try:
        return await run(request, values), offers
    finally:
        _offers.reset(token)
