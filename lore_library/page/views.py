"""The HTML of every page (LL-L10a-1), assembled on the server with ``html.escape``.

No template engine: each function returns one complete document as text. Every value that comes
from a library, the registry or a request is escaped.
"""

from urllib.parse import urlencode

from lore_library.page import render

escape = render.escape  # text of HTML, in text and in an attribute, whatever the value was


def view_url(library_id, path, **parameters):
    """The page address of one file of a library, with its optional query parameters."""
    query = {"path": path}
    query.update({name: value for name, value in parameters.items() if value is not None})
    return f"/page/libraries/{library_id}/view?{urlencode(query)}"


def _link(text, href, css="", title=None):
    attributes = f' class="{escape(css)}"' if css else ""
    if title is not None:
        attributes += f' title="{escape(title)}"'
    return f'<a{attributes} href="{escape(href)}">{escape(text)}</a>'


def document(title, content, *, status_text=None):
    """One complete page."""
    banner = f'<p class="page-status">{escape(status_text)}</p>' if status_text is not None else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escape(title)}</title>\n"
        '<link rel="stylesheet" href="/page/static/page.css">\n'
        "</head>\n"
        "<body>\n"
        '<header class="top">'
        '<a class="home" href="/page/libraries">LoreLibrary</a>'
        "</header>\n"
        f"{banner}"
        f'<main class="page">\n{content}\n</main>\n'
        "</body>\n"
        "</html>\n"
    )


def error_page(status, kind, detail=None):
    """A problem answered as a page: the status code, the kind and the detail. Never blank."""
    parts = [
        '<section class="error">',
        "<h1>出错了</h1>",
        f'<p class="error-status">状态码：{escape(status)}</p>',
        f'<p class="error-kind">错误种类：{escape(kind)}</p>',
    ]
    if detail:
        parts.append(f'<p class="error-detail">{escape(detail)}</p>')
    parts.append('<p><a class="back" href="/page/libraries">回到库列表</a></p>')
    parts.append("</section>")
    return document(f"出错了 {status}", "\n".join(parts), status_text=f"HTTP {status}")


def unsupported_body(path):
    return (
        '<section class="unsupported">'
        f"<p>{escape(path)}</p>"
        "<p>这个文件页面不显示，请到库里打开。</p>"
        "</section>"
    )


def unsupported_page(path):
    return document(path, unsupported_body(path))


def libraries_page(items, warnings=()):
    """The list of libraries: name, description, source count and article count."""
    rows = []
    for item in items:
        href = f"/page/libraries/{item['id']}"
        title = _link(item["title"] or item["name"], href)
        rows.append(
            '<li class="library">'
            f"<h2>{title}</h2>"
            f'<p class="library-name">{escape(item["name"])}</p>'
            f'<p class="description">{escape(item["description"])}</p>'
            f'<p class="stats">来源 {item["source_count"]} 篇，文章 {item["article_count"]} 篇</p>'
            "</li>"
        )
    if not rows:
        listing = '<p class="empty">还没有库。</p>'
    else:
        listing = '<ul class="libraries">\n' + "\n".join(rows) + "\n</ul>"
    warning_html = ""
    if warnings:
        warning_html = (
            '<ul class="warnings">' + "".join(f"<li>{escape(warning)}</li>" for warning in warnings) + "</ul>"
        )
    return document("知识库", f"<h1>知识库</h1>\n{listing}\n{warning_html}")


def build_tree(paths):
    """``paths`` of the library as a tree: ``{"dirs": {name: node}, "files": [path, ...]}``."""
    root = {"dirs": {}, "files": []}
    for path in paths:
        parts = path.split("/")
        node = root
        for part in parts[:-1]:
            node = node["dirs"].setdefault(part, {"dirs": {}, "files": []})
        node["files"].append(path)
    return root


def _tree_level(node, href_of, marks):
    items = []
    for name in sorted(node["dirs"]):
        child = node["dirs"][name]
        items.append(
            '<details class="dir">'
            f"<summary>{escape(name)}/</summary>\n"
            f'<div class="dir-children">\n{_tree_level(child, href_of, marks)}\n</div>'
            "</details>"
        )
    for path in sorted(node["files"]):
        filename = path.rsplit("/", 1)[-1]
        badges = "".join(
            f'<span class="badge {escape(css)}">{escape(label)}</span>' for label, css in marks.get(path, ())
        )
        items.append(
            '<div class="tree-file">'
            f'<a class="file-link" href="{escape(href_of(path))}">{escape(filename)}</a>'
            f"{badges}</div>"
        )
    return "\n".join(items)


def tree_html(tree, href_of, marks=None):
    """The tree of the library, layer by layer, each layer opened and closed by ``details``."""
    return f'<nav class="tree" aria-label="目录树">\n{_tree_level(tree, href_of, marks or {})}\n</nav>'


def sidebar_html(library_id, paths, marks=None):
    return tree_html(
        build_tree(paths),
        lambda path: view_url(library_id, path),
        marks,
    )


def library_page(title, name, overview, tree, *, uncommitted=0):
    """The page of one library: the tree on the left, the overview on the right."""
    notice = ""
    if uncommitted:
        notice = f'<p class="notice uncommitted">库里有 {uncommitted} 个没提交的改动</p>'
    compile_time = overview["last_compile"] or "还没有编译过"
    main = (
        "<h1>" + escape(title or name) + "</h1>\n"
        f'<p class="library-name">{escape(name)}</p>\n'
        f"{notice}\n"
        '<section class="overview">\n'
        "<h2>概况</h2>\n"
        f'<p class="count sources">来源：{overview["sources"]} 篇</p>\n'
        f'<p class="count articles">文章：{overview["articles"]} 篇</p>\n'
        f'<p class="count needs-recompile">待重写的文章：{overview["needs_recompile"]} 篇</p>\n'
        f'<p class="last-compile">上次编译：{escape(compile_time)}</p>\n'
        "</section>"
    )
    layout = (
        '<div class="two-columns">\n'
        f'<aside class="sidebar">\n<h2>目录</h2>\n{tree}\n</aside>\n'
        f'<section class="content">\n{main}\n</section>\n'
        "</div>"
    )
    return document(title or name, layout)


def view_page(title, content_html, *, sidebar, back=None, status_text=None):
    """A file shown on the right of the tree."""
    back_html = ""
    if back:
        back_html = f'<p class="back-row">{_link("返回", back, css="back")}</p>\n'
    layout = (
        '<div class="two-columns">\n'
        f'<aside class="sidebar">\n<h2>目录</h2>\n{sidebar}\n</aside>\n'
        '<section class="content">\n'
        f"{back_html}"
        f'<article class="file-view">\n<h1>{escape(title)}</h1>\n{content_html}\n</article>\n'
        "</section>\n"
        "</div>"
    )
    return document(title, layout, status_text=status_text)


def article_meta(fields, *, needs_recompile=False):
    """The header of an article: title, category, updated, confidence, tags, rewrite flag."""
    tags = fields.get("tags", [])
    if isinstance(tags, list):
        tag_text = "、".join(str(tag) for tag in tags)
    else:
        tag_text = str(tags)
    badge = ""
    if needs_recompile:
        badge = '<p class="rewrite-flag badge needs-recompile">待重写</p>'
    rows = [
        ("类别", fields.get("category", "")),
        ("更新日期", fields.get("updated", "")),
        ("置信度", fields.get("confidence", "")),
        ("标签", tag_text),
    ]
    listing = "".join(
        f'<div class="meta-field"><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>'
        for label, value in rows
        if value not in ("", None)
    )
    return f'<section class="article-meta">\n{badge}\n<dl class="meta">\n{listing}\n</dl>\n</section>'


def citation_table(rows):
    """The table of citations of an article. ``rows`` are the checks, in order."""
    if not rows:
        return '<section class="citations"><h2>出处</h2><p class="empty">没有出处。</p></section>'
    body = []
    for row in rows:
        status_class = "ok" if row["ok"] else "failed"
        status = "已核对" if row["ok"] else "未通过"
        reason = ""
        if not row["ok"]:
            reason = f'<span class="citation-reason">{escape(row.get("code") or "")}</span>'
            if row.get("detail"):
                reason += f'<span class="citation-detail">{escape(row["detail"])}</span>'
        lines = (
            f"第 {row['start_line']} 行"
            if row["start_line"] == row["end_line"]
            else f"第 {row['start_line']}–{row['end_line']} 行"
        )
        title = _link(row["title"], row["href"]) if row.get("href") else escape(row["title"])
        body.append(
            f'<tr class="citation-row {status_class}">'
            f'<td class="citation-key">{escape(row["key"])}</td>'
            f'<td class="citation-source">{title}</td>'
            f'<td class="citation-lines">{escape(lines)}</td>'
            f'<td class="citation-status {status_class}">{status}{reason}</td>'
            "</tr>"
        )
    return (
        '<section class="citations">\n<h2>出处</h2>\n'
        '<table class="citation-table">\n<thead><tr>'
        "<th>键</th><th>来源标题</th><th>行</th><th>核对</th>"
        "</tr></thead>\n<tbody>\n" + "\n".join(body) + "\n</tbody>\n</table>\n</section>"
    )


def frontmatter_details(head):
    """The front matter of a file, folded until opened."""
    if not head:
        return ""
    return (
        '<details class="frontmatter">'
        "<summary>文件头</summary>"
        f"<pre>{escape('---\n' + head + '\n---')}</pre>"
        "</details>"
    )


def markdown_page(head, body):
    """A Markdown file that is not an article, as the head and the rendered body."""
    return f'{frontmatter_details(head)}\n<div class="markdown">{render.markdown_html(body)}</div>'


def source_page(head, body_html, *, title, status=None):
    """The source page: the folded front matter and the numbered lines."""
    status_html = ""
    if status in ("expired", "superseded"):
        label = "过期" if status == "expired" else "被取代"
        css = "expired" if status == "expired" else "superseded"
        status_html = f'<p class="badge {css}">{label}</p>'
    return (
        f"{status_html}\n"
        f"{frontmatter_details(head)}\n"
        f'<div class="source" aria-label="{escape(title)}">\n{body_html}\n</div>'
    )
