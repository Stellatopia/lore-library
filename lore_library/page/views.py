"""The HTML of every page (LL-L10a-1), assembled on the server with ``html.escape``.

No template engine: each function returns one complete document as text. Every value that comes
from a library, the registry or a request is escaped.
"""

from urllib.parse import urlencode

from lore_library.library_disk import RAW_TYPES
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


def libraries_page(items, warnings=(), archived=(), archived_warnings=()):
    """The list of libraries: name, description, source count and article count; the libraries
    archived, each with its restore form; the form of a new library and the link to the page that
    adopts a directory of llm-wiki (LL-204)."""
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
    create_form = (
        '<section class="create-library">\n<h2>新建库</h2>\n'
        '<form method="post" action="/page/libraries" class="form">\n'
        '<label>名字 <input type="text" name="name" required></label>\n'
        '<label>标题 <input type="text" name="title"></label>\n'
        '<label>描述 <input type="text" name="description"></label>\n'
        '<button type="submit">新建库</button>\n'
        "</form>\n"
        f'<p class="adopt-link">{_link("接管 topics/ 下现成的目录", "/page/libraries/adopt")}</p>\n'
        "</section>"
    )
    warning_html = ""
    if warnings:
        warning_html = (
            '<ul class="warnings">' + "".join(f"<li>{escape(warning)}</li>" for warning in warnings) + "</ul>"
        )
    return document(
        "知识库",
        f"<h1>知识库</h1>\n{listing}\n{warning_html}\n"
        f"{archived_section(archived, archived_warnings)}\n{create_form}",
    )


def archived_section(archived, warnings):
    """The section of the archived libraries (LL-204): one row each, with its restore form. A
    library whose revision cannot be read is listed without the form, and the section says why."""
    if not archived:
        return ""
    parts = ['<section class="archived">\n<h2>已归档的库</h2>']
    if any(item["revision"] is None for item in archived) or warnings:
        parts.append(
            '<p class="warning-note">有的库读不到它的版本号，现在恢复不了；等服务下一次能读到再恢复。</p>'
        )
    if warnings:
        parts.append('<ul class="warnings">')
        parts += [f"<li>{escape(warning)}</li>" for warning in warnings]
        parts.append("</ul>")
    rows = []
    for item in archived:
        parts_of_row = [
            "<li>",
            f"<h3>{escape(item['title'] or item['name'])}</h3>",
            f'<p class="library-name">{escape(item["name"])}</p>',
            f'<p class="description">{escape(item["description"])}</p>',
        ]
        if item["revision"] is None:
            parts_of_row.append('<p class="warning-note">读不到它的版本号，现在恢复不了。</p>')
        else:
            parts_of_row.append(
                f'<form method="post" action="/page/libraries/{escape(item["id"])}/restore">\n'
                f'<input type="hidden" name="revision" value="{escape(item["revision"])}">\n'
                '<button type="submit">恢复</button>\n'
                "</form>"
            )
        parts_of_row.append("</li>")
        rows.append("\n".join(parts_of_row))
    parts.append('<ul class="archived-libraries">\n' + "\n".join(rows) + "\n</ul>")
    parts.append("</section>")
    return "\n".join(parts)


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


def library_page(title, name, overview, tree, *, library_id, uncommitted=0, revision=None, description=""):
    """The page of one library: the tree on the left, the overview on the right, the form that
    changes the title and the description (LL-204) and the link to the archive confirmation."""
    notice = ""
    if uncommitted:
        notice = f'<p class="notice uncommitted">库里有 {uncommitted} 个没提交的改动</p>'
    compile_time = overview["last_compile"] or "还没有编译过"
    base = f"/page/libraries/{escape(library_id)}"
    settings = (
        '<section class="settings">\n'
        "<h2>改标题和描述</h2>\n"
        f'<form method="post" action="{base}/settings">\n'
        f'<label>标题 <input type="text" name="title" value="{escape(title or name)}"></label>\n'
        f'<label>描述 <input type="text" name="description" value="{escape(description)}"></label>\n'
        f'<input type="hidden" name="revision" value="{escape(revision)}">\n'
        '<button type="submit">保存</button>\n'
        "</form>\n"
        "</section>"
    )
    actions = (
        '<section class="actions">\n'
        "<h2>上传来源</h2>\n"
        f'<form method="post" action="{base}/sources" enctype="multipart/form-data" '
        'data-waiting="#upload-waiting">\n'
        '<input type="file" name="file" required>\n'
        '<label>目录 <select name="type">\n'
        '<option value="">按扩展名自动</option>\n'
        + "".join(f'<option value="{escape(kind)}">{escape(kind)}</option>' for kind in RAW_TYPES)
        + "\n</select></label>\n"
        '<button type="submit">上传</button>\n'
        '<span id="upload-waiting" class="waiting"></span>\n'
        "</form>\n"
        "<h2>编译</h2>\n"
        f'<form method="post" action="{base}/compile" data-waiting="#compile-waiting">\n'
        '<button type="submit">编译</button>\n'
        '<span id="compile-waiting" class="waiting"></span>\n'
        "</form>\n"
        "<h2>提问</h2>\n"
        f'<form method="post" action="{base}/ask" data-waiting="#ask-waiting">\n'
        '<label>问题 <input type="text" name="question" required></label>\n'
        '<button type="submit">提问</button>\n'
        '<span id="ask-waiting" class="waiting"></span>\n'
        "</form>\n"
        "</section>"
    )
    main = (
        "<h1>" + escape(title or name) + "</h1>\n"
        f'<p class="library-name">{escape(name)}</p>\n'
        f"{notice}\n"
        '<section class="overview">\n'
        "<h2>概况</h2>\n"
        '<p class="count sources">'
        f"来源：{overview['sources']} 篇（{_link('来源列表', f'{base}/sources')}）</p>\n"
        f'<p class="count articles">文章：{overview["articles"]} 篇</p>\n'
        f'<p class="count needs-recompile">待重写的文章：{overview["needs_recompile"]} 篇</p>\n'
        f'<p class="last-compile">上次编译：{escape(compile_time)}</p>\n'
        f'<p class="archive-link">{_link("归档这个库", f"{base}/archive")}</p>\n'
        "</section>\n"
        f"{settings}\n"
        f"{actions}"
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


def sources_page(library_id, items, warnings=(), unreadable_count=0):
    """The list of the sources of a library: one row per source, the title linked to its page.

    ``items`` are the records of ``library.sources()``. ``warnings`` are the paths the library
    could not read and the sentences about a status written wrong; ``unreadable_count`` is how
    many of them could not be read at all, said in the sentence above the list.
    """
    parts = ['<section class="sources-list">', "<h1>来源列表</h1>"]
    if warnings:
        note = ""
        if unreadable_count:
            note = f'<p class="warning-note">有 {unreadable_count} 份来源的文件头读不了，没列进来。</p>'
        listed = "".join(f"<li>{escape(w)}</li>" for w in warnings)
        parts.append(note + f'<ul class="warnings">{listed}</ul>')
    if not items:
        parts.append('<p class="empty">还没有来源。</p>')
    else:
        rows = []
        for record in items:
            path = record["path"]
            filename = record.get("filename") or path.rsplit("/", 1)[-1]
            title = record.get("title") or filename
            status = record.get("status") or "current"
            label = {"current": "现行", "expired": "过期", "superseded": "被取代"}.get(status, status)
            fields = record.get("frontmatter") or {}
            valid_from = fields.get("lore_valid_from")
            valid_until = fields.get("lore_valid_until")
            if valid_from and valid_until:
                valid = f"{valid_from} 至 {valid_until}"
            elif valid_from or valid_until:
                valid = valid_from or valid_until
            else:
                valid = "没填"
            action = ""
            if record.get("format") == "pdf":
                action = _link(
                    "下载原件",
                    f"/page/libraries/{escape(library_id)}/sources/{escape(record['source_id'])}/original",
                    css="download",
                )
            rows.append(
                '<tr class="source-row">'
                f'<td class="source-title">{_link(title, view_url(library_id, path))}</td>'
                f'<td class="source-filename">{escape(filename)}</td>'
                f'<td class="source-type">{escape(record["type"])}</td>'
                f'<td class="source-ingested">{escape(record["ingested"])}</td>'
                f'<td class="source-status"><span class="badge {escape(status)}">{escape(label)}</span></td>'
                f'<td class="source-valid">{escape(valid)}</td>'
                f'<td class="source-actions">{action}</td>'
                "</tr>"
            )
        parts.append(
            '<table class="source-table">\n<thead><tr>'
            "<th>标题</th><th>文件名</th><th>类型</th><th>入库日期</th><th>状态</th><th>有效期</th><th>操作</th>"
            "</tr></thead>\n<tbody>\n" + "\n".join(rows) + "\n</tbody>\n</table>"
        )
    parts.append(f'<p><a class="back" href="/page/libraries/{escape(library_id)}">回到库</a></p>')
    parts.append("</section>")
    return document("来源列表", "\n".join(parts))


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


STATUS_LABELS = {"current": "现行", "expired": "过期", "superseded": "被取代"}


def _validity_line(valid_from, valid_until):
    """The validity dates of a source for the result page: 没填 where a date is missing."""
    return f"从 {escape(valid_from or '没填')} 到 {escape(valid_until or '没填')}（含当天）"


def source_actions(library_id, source_id, fields, current_sources):
    """The forms of the version operations for one source page, by the status it has now.

    ``fields`` is the front matter of the source, ``current_sources`` the ``(source_id, title)``
    of the other current sources of the library, for the supersede dropdown. No form of deletion:
    that is LL-207.
    """
    base = f"/page/libraries/{escape(library_id)}/sources/{escape(source_id)}"
    status = fields.get("lore_status", "current")
    parts = ['<section class="source-actions">']
    if status == "current":
        options = ['<option value="">没有，只是过期</option>']
        options += [
            f'<option value="{escape(other_id)}">{escape(title)}</option>'
            for other_id, title in current_sources
        ]
        parts += [
            "<h2>过期或被取代</h2>",
            f'<form method="post" action="{base}/expire" data-waiting="#{escape(source_id)}-expire-waiting">',
            '<label>有效期到哪天 <input type="date" name="valid_until"></label>',
            f'<label>被哪一份现行来源取代 <select name="replaced_by">{"".join(options)}</select></label>',
            '<label>原因 <input type="text" name="reason"></label>',
            '<button type="submit">标成过期或被取代</button>',
            f'<span id="{escape(source_id)}-expire-waiting" class="waiting"></span>',
            "</form>",
        ]
    else:
        parts += [
            "<h2>恢复成现行</h2>",
            '<form method="post" '
            f'action="{base}/reinstate" data-waiting="#{escape(source_id)}-reinstate-waiting">',
            '<button type="submit">恢复成现行</button>',
            f'<span id="{escape(source_id)}-reinstate-waiting" class="waiting"></span>',
            "</form>",
        ]
    validity_from = escape(fields.get("lore_valid_from") or "")
    validity_until = escape(fields.get("lore_valid_until") or "")
    validity_reason = escape(fields.get("lore_reason") or "")
    parts += [
        "<h2>改有效期和原因</h2>",
        f'<form method="post" action="{base}/validity" data-waiting="#{escape(source_id)}-validity-waiting">',
        f'<label>有效期从 <input type="date" name="valid_from" value="{validity_from}"></label>',
        f'<label>有效期到 <input type="date" name="valid_until" value="{validity_until}"></label>',
        f'<label>原因 <input type="text" name="reason" value="{validity_reason}"></label>',
        '<button type="submit">改有效期</button>',
        f'<span id="{escape(source_id)}-validity-waiting" class="waiting"></span>',
        "</form>",
        "</section>",
    ]
    return "\n".join(parts)


def source_result_page(library_id, action, body):
    """The result of an expire, a reinstate or a validity change, as ``ask_result_page`` is.

    ``body`` is the answer of the ``*_with`` function. ``body['superseded_by_path']``, which the
    route adds when it can, links the source that superseded this one.
    """
    source = body.get("source") or {}
    status = source.get("status") or ""
    titles = {
        "expire": "已过期" if status != "superseded" else "已被取代",
        "reinstate": "已恢复成现行",
        "validity": "已改有效期",
    }
    title = titles.get(action, "来源已更新")
    parts = ['<section class="source-result">', f"<h1>{escape(title)}</h1>"]
    validity_line = _validity_line(source.get("valid_from"), source.get("valid_until"))
    parts.append("<h2>这份来源现在的情况</h2>")
    parts.append(
        '<ul class="source-now">'
        f'<li class="source-file">文件：{escape(source.get("filename") or "")}</li>'
        f'<li class="source-status">状态：{escape(STATUS_LABELS.get(status, status))}</li>'
        f'<li class="source-validity">有效期：{validity_line}</li>'
        f'<li class="source-reason">原因：{escape(source.get("reason") or "没填")}</li>'
        "</ul>"
    )
    if status == "superseded" and source.get("superseded_by"):
        superseded_by_path = body.get("superseded_by_path")
        if superseded_by_path:
            href = view_url(library_id, superseded_by_path)
            parts.append(f'<p class="superseded-by">取代它的来源：{_link(superseded_by_path, href)}</p>')
        else:
            parts.append('<p class="superseded-by">取代它的来源已不在库里。</p>')
    parts.append("<h2>受影响的文章</h2>")
    affected = body.get("affected_articles") or []
    if not affected:
        parts.append('<p class="empty">没有文章引用它，不用重写。</p>')
    else:
        parts.append('<ul class="affected-articles">')
        parts += [f"<li>{_link(path, view_url(library_id, path))}</li>" for path in affected]
        parts.append("</ul>")
    for heading, key, css in (
        ("删掉的文章", "deleted_articles", "deleted-articles"),
        ("连带改过的来源", "changed_sources", "changed-sources"),
    ):
        listed = body.get(key) or []
        if not listed:
            continue
        parts.append(f"<h2>{heading}</h2>")
        parts.append(f'<ul class="{css}">')
        parts += [f"<li>{_link(path, view_url(library_id, path))}</li>" for path in listed]
        parts.append("</ul>")
    warnings = body.get("warnings") or []
    if warnings:
        parts.append('<ul class="warnings">')
        parts += [f"<li>{escape(warning)}</li>" for warning in warnings]
        parts.append("</ul>")
    href = view_url(library_id, source.get("path") or "")
    parts.append(f'<p class="revision">库现在是第 {escape(body.get("revision"))} 版</p>')
    library_href = f"/page/libraries/{escape(library_id)}"
    back_row = f"{_link('回到这份来源', href)}　{_link('回到库', library_href)}"
    parts.append(f'<p class="back-row">{back_row}</p>')
    parts.append("</section>")
    return document(title, "\n".join(parts))


ANSWER_STATUS = {
    "grounded": "有原文依据",
    "article_only": "只依据了 Wiki 文章，没有核到原文的行",
    "insufficient_evidence": "库里的材料不足以回答这个问题",
    "failed": "回答没有生成：模型调用出错，或者给出的出处核对不过",
}


def _error_text(error):
    code = error.get("code") or ""
    detail = error.get("detail") or ""
    return f"{code}: {detail}" if detail else code


def compile_result_page(library_id, report):
    """The result of a compile: status, counts, why an article was not accepted, elapsed time and
    whether the search index was updated."""
    library_href = f"/page/libraries/{escape(library_id)}"
    status = report.get("status") or ""
    articles = report.get("articles") or []
    parts = [
        '<section class="compile-result">',
        "<h1>编译结果</h1>",
        f'<p class="compile-status">状态：{escape(status)}</p>',
        f'<p class="compile-written">写了 {len(articles)} 篇</p>',
    ]
    if report.get("failure_reason"):
        detail = report.get("failure_detail")
        reason = f"{report['failure_reason']}" + (f"：{detail}" if detail else "")
        parts.append(f'<p class="compile-failure">失败原因：{escape(reason)}</p>')
    not_accepted = report.get("not_accepted") or []
    skipped = report.get("skipped") or []
    plan_errors = report.get("errors") or []
    parts.append(f'<p class="compile-refused">没通过 {len(not_accepted) + len(skipped)} 篇</p>')
    if not_accepted or skipped or plan_errors:
        parts.append('<ul class="compile-errors">')
        for item in not_accepted:
            reasons = "；".join(_error_text(error) for error in item.get("errors") or [])
            parts.append(f'<li><span class="slug">{escape(item.get("slug"))}</span>：{escape(reasons)}</li>')
        for item in skipped:
            parts.append(
                f'<li><span class="slug">{escape(item.get("slug"))}</span>：'
                f"{escape(item.get('code'))}（{escape(item.get('path'))}）</li>"
            )
        for error in plan_errors:
            parts.append(f"<li>{escape(_error_text(error))}</li>")
        parts.append("</ul>")
    survey = report.get("survey") or {}
    parts.append(f'<p class="compile-uncovered">没覆盖的来源：{int(survey.get("uncovered") or 0)} 份</p>')
    duration = report.get("duration_s")
    parts.append(
        f'<p class="compile-duration">用了 {escape(duration if duration is not None else "未知")} 秒</p>'
    )
    if report.get("index_error"):
        index_text = f"没有更新：{report['index_error']}"
    else:
        index_text = "已更新"
    parts.append(f'<p class="compile-index">检索索引：{escape(index_text)}</p>')
    parts.append(f'<p><a class="back" href="{library_href}">回到库</a></p>')
    parts.append("</section>")
    return document("编译结果", "\n".join(parts))


def ask_result_page(library_id, library_title, body):
    """The result of an ask: question, answer, references and the articles used."""
    status = body.get("grounding_status") or ""
    label = ANSWER_STATUS.get(status, status)
    parts = [
        '<section class="ask-result">',
        "<h1>提问结果</h1>",
        f'<p class="question">问题：{escape(body.get("question") or "")}</p>',
        f'<p class="answer-status {escape(status)}">{escape(label)}</p>',
        f'<div class="answer markdown">{render.markdown_html(body.get("answer") or "")}</div>',
        "<h2>出处</h2>",
    ]
    references = body.get("references") or []
    if not references:
        parts.append('<p class="empty">没有出处。</p>')
    else:
        parts.append('<ul class="references">')
        for reference in references:
            path = reference.get("path") or ""
            start = reference.get("start_line")
            end = reference.get("end_line")
            href = view_url(library_id, path, start=start, end=end)
            if reference.get("file_line_start") is not None:
                href += f"#L{reference['file_line_start']}"
            lines = f"第 {start} 行" if start == end else f"第 {start}–{end} 行"
            page = reference.get("page")
            page_text = f"，第 {page} 页" if page is not None else ""
            badge = ""
            if reference.get("status") in ("superseded", "expired"):
                css = escape(reference["status"])
                text = "被取代" if reference["status"] == "superseded" else "过期"
                badge = f' <span class="badge {css}">{text}</span>'
            title = reference.get("title") or path.rsplit("/", 1)[-1]
            parts.append(
                '<li class="reference">'
                f'<p class="reference-where">{escape(library_title)} · '
                f"{_link(title, href)}{badge} · {escape(lines + page_text)}</p>"
                f'<pre class="reference-text">{escape(reference.get("text") or "")}</pre>'
                "</li>"
            )
        parts.append("</ul>")
    articles = body.get("articles") or []
    if articles:
        parts.append("<h2>用到的文章</h2>")
        parts.append('<ul class="used-articles">')
        for article in articles:
            href = view_url(library_id, article.get("path") or "")
            parts.append(f"<li>{_link(article.get('title') or article.get('path'), href)}</li>")
        parts.append("</ul>")
    if body.get("run_id"):
        parts.append(f'<p class="run-id">处理记录：{escape(body["run_id"])}</p>')
    parts.append(f'<p><a class="back" href="/page/libraries/{escape(library_id)}">回到库</a></p>')
    parts.append("</section>")
    return document("提问结果", "\n".join(parts))


def archive_confirm_page(library_id, title, name, revision):
    """The page that asks whether to archive the library (LL-204): what archiving means, the
    reason it is done, and the revision the step is taken at."""
    base = f"/page/libraries/{escape(library_id)}"
    content = (
        '<section class="archive-confirm">\n'
        f"<h1>归档 {escape(title or name)}</h1>\n"
        '<ul class="what-happens">\n'
        "<li>归档以后，这个库从库列表里消失，不能编译、提问、上传、检索，直到恢复。</li>\n"
        "<li>库里的文件一个不删：整个目录挪到归档的地方，恢复时原样搬回来。</li>\n"
        "<li>想好了再点：恢复要去库列表的「已归档的库」那一节。</li>\n"
        "</ul>\n"
        f'<form method="post" action="{base}/archive">\n'
        '<label>原因（可不填） <input type="text" name="reason"></label>\n'
        f'<input type="hidden" name="revision" value="{escape(revision)}">\n'
        '<button type="submit">归档</button>\n'
        "</form>\n"
        f'<p><a class="back" href="{base}">回到库</a></p>\n'
        "</section>"
    )
    return document(f"归档 {title or name}", content)


def adopt_list_page(names):
    """The page that lists the directories below ``topics/`` that no library holds yet (LL-204)."""
    parts = ['<section class="adopt-list">', "<h1>接管 topics/ 下现成的目录</h1>"]
    if not names:
        parts.append('<p class="empty">topics/ 下没有还没接管的目录。</p>')
    else:
        rows = [
            f'<li class="adopt-dir">{escape(name)} '
            f"{_link('接管', '/page/libraries/adopt/confirm?' + urlencode({'name': name}))}</li>"
            for name in names
        ]
        parts.append('<ul class="adopt-dirs">\n' + "\n".join(rows) + "\n</ul>")
    parts.append('<p><a class="back" href="/page/libraries">回到库列表</a></p>')
    parts.append("</section>")
    return document("接管目录", "\n".join(parts))


def adopt_confirm_page(name):
    """The page that asks whether to adopt the directory ``name`` (LL-204): what adopting does,
    and nothing else — the name is taken from the query, the confirmation from the form."""
    content = (
        '<section class="adopt-confirm">\n'
        f"<h1>接管 {escape(name)}</h1>\n"
        '<ul class="what-happens">\n'
        "<li>这个目录从此是 LoreLibrary 的一个库，里面的文件一个不改地留着。</li>\n"
        "<li>它要还不是 Git 仓库，就成了一个；是的话，加上两条本地配置。</li>\n"
        "<li>它的 .gitignore 里没有 .lore/ 就加一行，然后提交一次。</li>\n"
        "<li>登记表里多一条；标题和描述从它自己的 config.md 读。</li>\n"
        "</ul>\n"
        '<form method="post" action="/page/libraries/adopt">\n'
        f'<input type="hidden" name="name" value="{escape(name)}">\n'
        '<input type="hidden" name="confirm" value="yes">\n'
        '<button type="submit">确认接管</button>\n'
        "</form>\n"
        '<p><a class="back" href="/page/libraries/adopt">回到接管列表</a></p>\n'
        "</section>"
    )
    return document(f"接管 {name}", content)
