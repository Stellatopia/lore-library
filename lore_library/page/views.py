"""The HTML of every page (LL-L10a-1), assembled on the server with ``html.escape``.

No template engine: each function returns one complete document as text. Every value that comes
from a library, the registry or a request is escaped.
"""

import difflib
import posixpath
from hashlib import sha256
from urllib.parse import quote, urlencode

from lore_library import frontmatter
from lore_library.citations import CitationError, parse_article
from lore_library.frontmatter import FrontmatterError
from lore_library.library_disk import RAW_TYPES
from lore_library.network.graph import MOST_PAGE, NEIGHBOR_PAGE, NODE_PAGE
from lore_library.page import render
from lore_library.source_view import SourceFileError, make_raw_source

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
        '<nav class="sections">'
        '<a href="/page/libraries">个人库</a> '
        '<a href="/page/networks">知识网</a>'
        "</nav>"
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


def _home_mention(marker, name):
    if any(character.isspace() or character in '@#"\\' for character in name):
        escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        return f'{marker}"{escaped}"'
    return f"{marker}{name}"


def _home_form(message):
    return (
        '<form method="post" action="/page/ask" class="form home-form" data-waiting="#home-ask-waiting">\n'
        '<label for="home-message">问题</label>\n'
        f'<textarea id="home-message" name="message" rows="3" required>{escape(message)}</textarea>\n'
        '<button type="submit">提问</button>\n'
        '<span id="home-ask-waiting" class="waiting"></span>\n'
        '<p class="form-note">用 @库名 指定一个或两个个人库，用 #知识网名 指定一个知识网；'
        "也可以直接写出名字。</p>\n"
        "</form>"
    )


def _home_chooser(chooser):
    """The candidates of an unclear or duplicated scope; each button runs that one scope."""
    choices = []
    for item in chooser["candidates"]:
        kind = "个人库" if item.kind == "library" else "知识网"
        detail = f"（{item.name}）" if item.name and item.name != item.label else ""
        choices.append(
            '<li><button type="submit" name="scope" value="'
            f'{escape(item.value)}">{escape(item.label)} '
            f'<span class="scope-kind">{kind}{escape(detail)}</span></button></li>'
        )
    listing = (
        '<p class="empty">没有可选的个人库或知识网。</p>'
        if not choices
        else (
            '<form method="post" action="/page/ask" class="scope-choices">\n'
            f'<input type="hidden" name="question" value="{escape(chooser["question"])}">\n'
            "<ul>\n" + "\n".join(choices) + "\n</ul>\n"
            "</form>"
        )
    )
    return (
        '<section class="scope-chooser">\n'
        f'<p class="scope-message">{escape(chooser["message"])}</p>\n'
        f"{listing}\n"
        "</section>"
    )


def _home_exchange(exchange):
    """One exchange of the home dialog: the question on the right, the answer on the left."""
    body = exchange["body"]
    status = body.get("grounding_status") or ""
    label = ANSWER_STATUS.get(status, status)
    parts = [
        '<section class="home-answer">',
        f'<p class="selected-scope">已选范围：{escape(exchange["scope_label"])}</p>',
        '<div class="chat">',
        '<div class="chat-question">',
        f'<p class="question">问题：{escape(exchange["question"])}</p>',
        "</div>",
        '<div class="chat-answer">',
        f'<p class="answer-status {escape(status)}">{escape(label)}</p>',
        f'<div class="answer markdown">{render.markdown_html(body.get("answer") or "")}</div>',
        "<h2>出处</h2>",
        _references_html(body.get("references") or [], exchange["titles"]),
    ]
    articles = _articles_html(body.get("articles") or [], exchange["titles"], show_library=True)
    if articles:
        parts.append(articles)
    if body.get("run_id"):
        parts.append(f'<p class="run-id">处理记录：{escape(body["run_id"])}</p>')
    if body.get("build_id"):
        parts.append(f'<p class="network-build">知识网索引：第 {escape(body.get("generation"))} 版</p>')
    parts.extend(["</div>", "</div>", "</section>"])
    return "\n".join(parts)


def libraries_page(
    items,
    warnings=(),
    archived=(),
    archived_warnings=(),
    preselected_network=None,
    pending_query="",
    message=None,
    exchange=None,
    chooser=None,
):
    """The list of libraries: name, description, source count and article count; the libraries
    archived, each with its restore form; the form of a new library and the link to the page that
    adopts a directory of llm-wiki (LL-204). The home dialog (issue #360) is the one search
    entry: it asks one or two personal libraries or one knowledge network."""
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
    selected = ""
    if preselected_network is not None:
        href = f"/page/networks/{escape(preselected_network['id'])}"
        selected += (
            '<p class="network-preselected">已为检索预选知识网：'
            f"{_link(preselected_network['name'], href)}"
            "（搜索从首页发起，使用这个知识网）</p>\n"
        )
    if pending_query:
        selected += f'<p class="pending-query">待检索词：{escape(pending_query)}</p>\n'
    if message is None:
        if preselected_network is not None:
            message = _home_mention("#", preselected_network["name"])
            if pending_query:
                message += f" {pending_query}"
        else:
            message = pending_query
    dialog = ['<section class="home-ask">', "<h2>提问</h2>"]
    if exchange is not None:
        dialog.append(_home_exchange(exchange))
    if chooser is not None:
        dialog.append(_home_chooser(chooser))
    dialog.append(_home_form(message))
    dialog.append("</section>")
    return document(
        "知识库",
        f"<h1>知识库</h1>\n{selected}{listing}\n{warning_html}\n"
        f"{archived_section(archived, archived_warnings)}\n" + "\n".join(dialog) + "\n" + create_form,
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


def _search_form(action, waiting_id, query=None):
    """The form of a search: the words, at most how many hits, the waiting marker."""
    value = f' value="{escape(query)}"' if query else ""
    options = "".join(
        f'<option value="{number}"{" selected" if number == 5 else ""}>{number}</option>'
        for number in (5, 10, 20)
    )
    return (
        f'<form method="post" action="{escape(action)}" data-waiting="#{escape(waiting_id)}">\n'
        f'<label>检索词 <input type="text" name="query" required{value}></label>\n'
        f'<label>最多几条 <select name="top_k">\n{options}\n</select></label>\n'
        '<button type="submit">检索</button>\n'
        f'<span id="{escape(waiting_id)}" class="waiting"></span>\n'
        "</form>"
    )


def _index_health_fields(status):
    """The health lines shared by the library page and the index status pages: whether QMD is
    reachable, whether the index was built for this library, and when it last succeeded."""
    health = status.get("health")
    if health is None:
        if status.get("qmd_available") is False:
            health = "unavailable"
        elif status.get("built") is False:
            health = "missing"
        elif status.get("built") is True:
            health = "available"
    if health == "unavailable":
        qmd, index = "不可用", "不可用"
    elif health == "missing":
        qmd, index = "可用", "缺失"
    elif health == "available":
        qmd, index = "可用", "已建过"
    else:
        qmd, index = "未知", "未知"
    last = status.get("last_updated_at")
    return [
        f'<p class="index-qmd">QMD：{qmd}</p>',
        f'<p class="index-built">索引：{index}</p>',
        f'<p class="index-updated">上次成功更新：{escape(last) if last else "没有"}</p>',
    ]


def library_page(
    title,
    name,
    overview,
    tree,
    *,
    library_id,
    uncommitted=0,
    revision=None,
    description="",
    index_status=None,
):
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
    reads = _link("积压清单", f"{base}/backlog")
    reads += f"　{_link('关系', f'{base}/relations')}"
    reads += f"　{_link('索引状态', f'{base}/index')}"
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
        '<label>有效期从 <input type="date" name="valid_from"></label>\n'
        '<label>有效期到（含当天） <input type="date" name="valid_until"></label>\n'
        '<label>原因 <input type="text" name="reason" maxlength="500"></label>\n'
        '<button type="submit">上传</button>\n'
        '<span id="upload-waiting" class="waiting"></span>\n'
        "</form>\n"
        "<h2>编译</h2>\n"
        f'<form method="post" action="{base}/compile" data-waiting="#compile-waiting">\n'
        '<button type="submit">编译</button>\n'
        '<span id="compile-waiting" class="waiting"></span>\n'
        "</form>\n"
        f'<form method="post" action="{base}/compile" data-waiting="#compile-all-waiting">\n'
        '<input type="hidden" name="scope" value="all">\n'
        '<button type="submit">全量编译</button>\n'
        '<span id="compile-all-waiting" class="waiting"></span>\n'
        "</form>\n"
        f'<p class="form-note">全量编译把每份来源都当作没覆盖、每篇文章都当作待重写，比平时慢得多。</p>\n'
        "<h2>索引</h2>\n"
        + ("".join(_index_health_fields(index_status)) + "\n" if index_status is not None else "")
        + f'<form method="post" action="{base}/index" data-waiting="#index-rebuild-waiting">\n'
        '<button type="submit">重建索引</button>\n'
        '<span id="index-rebuild-waiting" class="waiting"></span>\n'
        "</form>\n"
        "<h2>提问</h2>\n"
        f'<form method="post" action="{base}/ask" data-waiting="#ask-waiting">\n'
        '<label>问题 <input type="text" name="question" required></label>\n'
        '<button type="submit">提问</button>\n'
        '<span id="ask-waiting" class="waiting"></span>\n'
        "</form>\n"
        "<h2>检索</h2>\n"
        f"{_search_form(f'{base}/search', 'library-search-waiting')}\n"
        '<p class="form-note">在原文和文章里找词，不让模型回答。</p>\n'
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
        f'<p class="reads">{reads}</p>\n'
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


def history_link(library_id, path, back=None):
    """The 历史 line shown above the body of a source or an article: one link to its history.

    ``back`` is the address the history page returns to: the file as it is now.
    """
    query = {"path": path}
    if back:
        query["back"] = back
    href = f"/page/libraries/{library_id}/history?{urlencode(query)}"
    return f'<p class="history-link">{_link("历史", href)}</p>'


def history_page(library_id, path, back, listing):
    """The list of the commits of one file, newest first, one row per commit.

    ``listing`` is the answer of ``history_listing``: whether the file exists now, how many
    revisions the library has, and the commits that changed the file.
    """
    filename = path.rsplit("/", 1)[-1]
    base = f"/page/libraries/{escape(library_id)}"
    parts = ['<section class="history">', f"<h1>历史：{escape(filename)}</h1>"]
    commits = listing.get("commits") or []
    if listing.get("exists"):
        parts.append(
            f'<p class="history-summary">库现在一共第 {escape(listing.get("revisions"))} 版，'
            f"这个文件改过 {len(commits)} 次</p>"
        )
    else:
        parts.append('<p class="history-summary">这个文件现在不在库里了，下面是它还在的时候的记录</p>')
    if not commits:
        parts.append('<p class="empty">没有记录</p>')
    else:
        rows = []
        for entry in commits:
            query = {"path": path, "revision": entry.get("revision")}
            if back:
                query["back"] = back
            href = f"/page/libraries/{library_id}/history/view?{urlencode(query)}"
            diff_href = f"/page/libraries/{library_id}/history/diff?{urlencode(query)}"
            rows.append(
                '<tr class="history-row">'
                f'<td class="history-revision">{_link(entry.get("revision"), href)}</td>'
                f'<td class="history-time">{escape(entry.get("committed_at") or "")}</td>'
                f'<td class="history-operation">{escape(entry.get("operation") or "")}</td>'
                f'<td class="history-summary">{escape(entry.get("summary") or "")}</td>'
                f'<td class="history-diff-link">{_link("查看改动", diff_href)}</td>'
                "</tr>"
            )
        parts.append(
            '<table class="history-table">\n<thead><tr>'
            "<th>版本</th><th>时间</th><th>操作</th><th>说明</th><th>改动</th>"
            "</tr></thead>\n<tbody>\n" + "\n".join(rows) + "\n</tbody>\n</table>"
        )
    backs = []
    if listing.get("exists") and back:
        backs.append(_link("回到这份文件", back))
    backs.append(_link("回到库", base))
    parts.append(f'<p class="back-row">{"　".join(backs)}</p>')
    parts.append("</section>")
    return document(f"历史：{filename}", "\n".join(parts))


def text_diff(before, after, before_label, after_label):
    """The plain unified diff of two versions of a text file, without color."""
    lines = difflib.unified_diff(
        before.splitlines(),
        after.splitlines(),
        fromfile=before_label,
        tofile=after_label,
        lineterm="",
    )
    return "\n".join(lines)


def history_diff_page(library_id, path, back, before_label, after_label, diff_text, note=None):
    """The difference between one revision of a file and the one before it, as plain text."""
    base = f"/page/libraries/{escape(library_id)}"
    filename = path.rsplit("/", 1)[-1]
    parts = ['<section class="history-diff">', f"<h1>版本差异：{escape(filename)}</h1>"]
    parts.append(f'<p class="diff-summary">对比 {escape(before_label)} 和 {escape(after_label)}</p>')
    if note:
        parts.append(f'<p class="diff-note">{escape(note)}</p>')
    if diff_text:
        parts.append(f'<pre class="diff-text">{escape(diff_text)}</pre>')
    elif not note:
        parts.append('<p class="empty">两版内容没有不同</p>')
    history_href = f"{base}/history?{urlencode({'path': path})}"
    backs = []
    if back:
        backs.append(_link("返回", back))
    backs.append(_link("回到历史", history_href))
    backs.append(_link("回到库", base))
    parts.append(f'<p class="back-row">{"　".join(backs)}</p>')
    parts.append("</section>")
    return document(f"版本差异：{filename}", "\n".join(parts))


def revision_body(answer):
    """The content of one revision of a file, shown the way that kind of file is shown now.

    ``answer`` is the answer of ``history_content`` without its bytes: a raw source gets the
    folded front matter and the numbered lines, another Markdown file the rendered body, any
    other file its text in a ``pre``. A raw file that cannot be read as one falls back to the
    Markdown and then the ``pre`` rendering.
    """
    path = answer.get("path") or ""
    content = answer.get("content") or ""
    if path.startswith("raw/") and path.endswith(".md"):
        try:
            source = make_raw_source(path, content.encode("utf-8"))
        except (SourceFileError, FrontmatterError):
            pass
        else:
            head, _ = frontmatter.split(content)
            body_html = render.source_body_html(source.body, line_offset=source.line_offset)
            return (
                f"{frontmatter_details(head)}\n"
                f'<div class="source" aria-label="{escape(path)}">\n{body_html}\n</div>'
            )
    if path.endswith(".md"):
        head, body = frontmatter.split(content)
        try:
            frontmatter.load(head)
            return markdown_page(head, body)
        except FrontmatterError:
            pass
    return f'<pre class="revision-text">{escape(content)}</pre>'


def revision_page(library_id, path, back, answer, sidebar):
    """One revision of a file, on the right of the tree, said not to be the current content."""
    filename = path.rsplit("/", 1)[-1]
    revision = answer.get("revision")
    commit = (answer.get("commit") or "")[:7]
    label = f"第 {revision} 版" if revision is not None else commit
    title = f"{label}：{filename}"
    status = f"这是 {answer.get('committed_at') or ''} 的 {label}，不是现在的内容"
    content = revision_body(answer)
    return view_page(title, content, sidebar=sidebar, back=back, status_text=status)


def _meta_listing(rows):
    """The definition list of a meta block: one ``dt`` and one ``dd`` per row that says something."""
    return "".join(
        f'<div class="meta-field"><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>'
        for label, value in rows
        if value not in ("", None)
    )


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
    meta = f'<dl class="meta">\n{_meta_listing(rows)}\n</dl>'
    return f'<section class="article-meta">\n{badge}\n{meta}\n</section>'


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


def rejection_notice(decision):
    return (
        '<div class="source-rejection"><strong>已拒绝</strong>'
        f"<p>拒绝知识网：{escape(decision['network'])}</p>"
        f"<p>拒绝原因：{escape(decision['reason'])}</p>"
        "<p>如需提交不同内容，请作为新文件上传。</p></div>"
    )


def sources_page(library_id, items, warnings=(), unreadable_count=0, *, rejections=None):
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
            status = record.get("status") or ""
            label = {"current": "现行", "expired": "过期", "superseded": "被取代"}.get(
                status, status or "没填"
            )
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
            decision = (rejections or {}).get(record.get("source_id"))
            notice = rejection_notice(decision) if decision else ""
            rows.append(
                '<tr class="source-row">'
                f'<td class="source-title">{_link(title, view_url(library_id, path))}{notice}</td>'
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


STATUS_TEXT = {"current": "现行", "expired": "过期", "superseded": "被取代"}


def source_meta(fields, status):
    """The state of a source, shown without opening the folded front matter: the status, the day it
    was ingested and its id, the validity, and the reason when there is one. A field the front
    matter does not name says so; the reason names no row of its own then."""
    valid_from = fields.get("lore_valid_from")
    valid_until = fields.get("lore_valid_until")
    if valid_from and valid_until:
        validity = f"{valid_from} 至 {valid_until}（含当天）"
    else:
        validity = valid_from or valid_until or "没填"
    rows = [
        ("状态", STATUS_TEXT.get(status, status or "没填")),
        ("入库", fields.get("ingested") or "没填"),
        ("编号", fields.get("lore_sha256") or "没填"),
        ("有效期", validity),
    ]
    if fields.get("lore_reason"):
        rows.append(("原因", str(fields["lore_reason"])))
    return f'<section class="source-meta">\n<dl class="meta">\n{_meta_listing(rows)}\n</dl>\n</section>'


def source_page(head, body_html, *, title, status=None, fields=None):
    """The source page: the state of the source, the folded front matter and the numbered lines."""
    status_html = ""
    if status in ("expired", "superseded"):
        label = "过期" if status == "expired" else "被取代"
        css = "expired" if status == "expired" else "superseded"
        status_html = f'<p class="badge {css}">{label}</p>'
    return (
        f"{status_html}\n"
        f"{source_meta(fields or {}, status)}\n"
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
    of the other current sources of the library, for the supersede dropdown. Deletion is not
    here: it is one link away, to its own confirm page (``source_danger_zone``, LL-207).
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


def source_danger_zone(library_id, source_id):
    """The one link to the removal confirm page, set apart from the version operations (LL-207).

    No form here: the deletion is irreversible, so the post happens from its own page, after a
    checkbox and a reason.
    """
    href = f"/page/libraries/{escape(library_id)}/sources/{escape(source_id)}/remove"
    return f'<section class="source-danger">{_link("删除这份来源", href, css="danger-link")}</section>'


def remove_confirm_page(library_id, source_id, title, filename, is_pdf, affected, warnings, back):
    """The page that confirms the removal of one source (LL-207).

    It says what is deleted, which articles change, that the step cannot be undone; the form asks
    for a checkbox and a reason before it posts to the same address. ``affected`` holds the
    articles that cite the source below the three article categories, as ``_mark_articles`` saw
    them when the page was opened.
    """
    base = f"/page/libraries/{escape(library_id)}/sources/{escape(source_id)}"
    parts = [
        '<section class="remove-confirm">',
        "<h1>删除这份来源</h1>",
        '<p class="remove-source-name">标题：'
        f"{escape(title or '没填')}　文件名：{escape(filename or '没填')}</p>",
        "<h2>会删掉什么</h2>",
        '<ul class="remove-what">',
        "<li>这份来源的文件。</li>",
    ]
    if is_pdf:
        parts.append("<li>上传时的原件和位置表。</li>")
    parts += [
        "</ul>",
        '<p class="remove-warning">这一步撤不回。</p>',
        "<h2>会改到哪些文章</h2>",
    ]
    if affected:
        parts.append('<ul class="remove-affected">')
        for path in affected:
            parts.append(
                "<li>"
                f"{_link(path, view_url(library_id, path))}"
                "——里面引用它的地方会被删掉；<code>sources</code> 里只有它的文章会整篇删掉。</li>"
            )
        parts.append("</ul>")
    else:
        parts.append('<p class="empty">没有文章引用它。</p>')
    if warnings:
        parts.append('<ul class="warnings">')
        parts += [f"<li>{escape(warning)}</li>" for warning in warnings]
        parts.append("</ul>")
    parts += [
        '<p class="form-note">打开这一页的时候是上面这样；提交前库可能又变了。</p>',
        f'<form method="post" action="{base}/remove">',
        '<label><input type="checkbox" name="confirm" value="yes" required> 我知道这一步撤不回</label>',
        "<label>原因（写进提交说明，以后在历史里看得到） "
        '<input type="text" name="reason" required maxlength="500"></label>',
        '<button type="submit">确认删除</button>',
        "</form>",
        f'<p class="back-row">{_link("不删，回去", back)}</p>',
        "</section>",
    ]
    return document("删除这份来源", "\n".join(parts))


def source_result_page(library_id, action, body):
    """The result of an expire, a reinstate, a validity change or a removal, as ``ask_result_page``
    is.

    ``body`` is the answer of the ``*_with`` function. ``body['superseded_by_path']``, which the
    route adds when it can, links the source that superseded this one; ``body['reason']``, which
    the removal route adds, is the sentence the user gave (LL-207).
    """
    source = body.get("source") or {}
    status = source.get("status") or ""
    titles = {
        "expire": "已过期" if status != "superseded" else "已被取代",
        "reinstate": "已恢复成现行",
        "validity": "已改有效期",
        "remove": "已删除",
    }
    title = titles.get(action, "来源已更新")
    parts = ['<section class="source-result">', f"<h1>{escape(title)}</h1>"]
    if action == "remove":
        parts.append(
            '<p class="removed-file">已删除：'
            f"{escape(source.get('filename') or source.get('path') or '这份来源')}</p>"
        )
        if reason := body.get("reason"):
            parts.append(f'<p class="source-reason">原因：{escape(reason)}</p>')
    else:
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
    removing = action == "remove"
    parts.append(f"<h2>{'改写的文章' if removing else '受影响的文章'}</h2>")
    affected = body.get("affected_articles") or []
    if not affected:
        empty = "没有文章要改。" if removing else "没有文章引用它，不用重写。"
        parts.append(f'<p class="empty">{empty}</p>')
    else:
        parts.append('<ul class="affected-articles">')
        parts += [f"<li>{_link(path, view_url(library_id, path))}</li>" for path in affected]
        parts.append("</ul>")
    deleted = body.get("deleted_articles") or []
    if deleted or removing:
        parts.append("<h2>删掉的文章</h2>")
        if deleted:
            parts.append('<ul class="deleted-articles">')
            # the files are gone: their paths as text, never a link back to a 404 (LL-207)
            parts += [f"<li>{escape(path)}</li>" for path in deleted]
            parts.append("</ul>")
        else:
            parts.append('<p class="empty">没有文章被整篇删掉。</p>')
    changed = body.get("changed_sources") or []
    if changed:
        parts.append("<h2>连带改过的来源</h2>")
        parts.append('<ul class="changed-sources">')
        parts += [f"<li>{_link(path, view_url(library_id, path))}</li>" for path in changed]
        parts.append("</ul>")
    warnings = body.get("warnings") or []
    if warnings:
        parts.append('<ul class="warnings">')
        parts += [f"<li>{escape(warning)}</li>" for warning in warnings]
        parts.append("</ul>")
    parts.append(f'<p class="revision">库现在是第 {escape(body.get("revision"))} 版</p>')
    library_href = f"/page/libraries/{escape(library_id)}"
    if removing:
        back_row = _link("回到库", library_href)  # the source is gone; no link back to a 404
    else:
        href = view_url(library_id, source.get("path") or "")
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


def error_text(error):
    code = error.get("code") or ""
    detail = error.get("detail") or ""
    return f"{code}: {detail}" if detail else code


MISSING_COMPILE_REASON = "报告里没有记"


def _backlog_reason(item, reasons):
    for key in (item.get("slug"), item.get("path")):
        if key and reasons and reasons.get(key):
            return reasons[key]
    return MISSING_COMPILE_REASON


def backlog_page(library_id, survey, reasons=None):
    """The three lists of the backlog of a library, as ``survey`` holds them: a current source no
    article covers, an article flagged for a rewrite, an article whose stale sources went out of
    step with what its front matter records. Each row carries the failure reason the compile
    report records for it, or says the report does not record one. ``warnings`` are the articles
    that cannot be read."""
    base = f"/page/libraries/{escape(library_id)}"
    parts = ['<section class="backlog">', "<h1>积压清单</h1>"]
    sections = (
        (
            "没覆盖的来源",
            "现行、却没有任何文章引用它的来源。给它们写文章，或者等下一次全量编译。",
            [
                (
                    item,
                    f"{_link(item.get('title') or item['path'], view_url(library_id, item['path']))}"
                    f"（{escape(item.get('type') or '')}）",
                )
                for item in survey.get("uncovered") or []
            ],
        ),
        (
            "待重写的文章",
            "文件头里记着待重写的文章。",
            [
                (
                    item,
                    _link(item.get("title") or item["path"], view_url(library_id, item["path"])),
                )
                for item in survey.get("flagged") or []
            ],
        ),
        (
            "过时的文章",
            "引用了过期或被取代的来源、文件头里记的却对不上的文章。",
            [
                (
                    item,
                    _link(item.get("title") or item["path"], view_url(library_id, item["path"])),
                )
                for item in survey.get("stale") or []
            ],
        ),
    )
    for heading, note, items in sections:
        parts.append("<h2>" + escape(heading) + "</h2>")
        parts.append(f'<p class="section-note">{escape(note)}</p>')
        if not items:
            parts.append('<p class="empty">没有</p>')
        else:
            rows = [
                '<tr class="backlog-row">'
                f'<td class="backlog-item">{item_html}</td>'
                f'<td class="backlog-reason">{escape(_backlog_reason(item, reasons))}</td>'
                "</tr>"
                for item, item_html in items
            ]
            parts.append(
                '<table class="backlog-table">\n<thead><tr><th>篇目</th><th>原因</th></tr></thead>\n'
                "<tbody>\n" + "\n".join(rows) + "\n</tbody>\n</table>"
            )
    warnings = survey.get("warnings") or []
    if warnings:
        parts.append('<ul class="warnings">')
        parts += [f"<li>{escape(warning)}</li>" for warning in warnings]
        parts.append("</ul>")
    parts.append(f'<p><a class="back" href="{base}">回到库</a></p>')
    parts.append("</section>")
    return document("积压清单", "\n".join(parts))


RELATION_SECTIONS = (
    ("article-cites-source", "文章引用来源"),
    ("article-see-also", "文章互见"),
    ("concept-relation", "概念关系"),
    ("source-supersedes", "来源取代"),
)


def relations_page(library_id, relations):
    """The lines of ``lore/relations.jsonl`` in one table per kind. The columns of a table are
    every key of the kind, in the order it first appeared; the values are text, never links."""
    base = f"/page/libraries/{escape(library_id)}"
    parts = ['<section class="relations">', "<h1>关系</h1>"]
    for kind, heading in RELATION_SECTIONS:
        rows = [row for row in relations if row.get("kind") == kind]
        parts.append("<h2>" + escape(heading) + "</h2>")
        if not rows:
            parts.append('<p class="empty">没有</p>')
            continue
        columns = []
        for row in rows:
            for key in row:
                if key not in columns:
                    columns.append(key)
        body = []
        for row in rows:
            values = []
            for key in columns:
                value = row.get(key)
                if isinstance(value, list):
                    text = "、".join(str(item) for item in value)
                elif value is None:
                    text = ""
                else:
                    text = str(value)
                values.append(f'<td class="relation-value">{escape(text)}</td>')
            body.append('<tr class="relation-row">' + "".join(values) + "</tr>")
        head = "".join(f"<th>{escape(column)}</th>" for column in columns)
        parts.append(
            '<table class="relation-table">\n<thead><tr>'
            + head
            + "</tr></thead>\n<tbody>\n"
            + "\n".join(body)
            + "\n</tbody>\n</table>"
        )
    parts.append(f'<p><a class="back" href="{base}">回到库</a></p>')
    parts.append("</section>")
    return document("关系", "\n".join(parts))


def _index_fields(status, duration=None):
    """The lines of the index status, shared by the status page and the result of a rebuild."""
    collections = status.get("collections") or {}
    wiki, raw = collections.get("wiki"), collections.get("raw")
    raw_files = status.get("raw_files")
    parts = [
        *_index_health_fields(status),
        '<p class="index-engine">引擎：'
        f"{escape(status.get('engine') or '')}，方式：{escape(status.get('mode') or '')}</p>",
        '<p class="index-collection">wiki collection：'
        f"{escape(wiki or '')}，{escape(status.get('wiki_files'))} 个文件</p>",
        '<p class="index-collection">raw collection：'
        + (f"{escape(raw)}，{escape(raw_files)} 个文件" if raw else "没有")
        + "</p>",
    ]
    if status.get("dirty"):
        parts.append('<p class="notice">有没提交的改动，数字可能不准。</p>')
    if status.get("current"):
        parts.append('<p class="index-current">索引是最新的。</p>')
    else:
        parts.append('<p class="index-current">索引落后了，重建一下。</p>')
    if duration is not None:
        parts.append(f'<p class="index-duration">用了 {escape(duration)} 秒</p>')
    return parts


def index_page(library_id, status):
    """The status of the search index of a library, read only, with the form that rebuilds it."""
    base = f"/page/libraries/{escape(library_id)}"
    parts = ['<section class="index">', "<h1>索引状态</h1>", *_index_fields(status)]
    parts += [
        f'<form method="post" action="{base}/index" data-waiting="#index-rebuild-waiting">\n'
        '<button type="submit">重建索引</button>\n'
        '<span id="index-rebuild-waiting" class="waiting"></span>\n'
        "</form>",
        f'<p><a class="back" href="{base}">回到库</a></p>',
        "</section>",
    ]
    return document("索引状态", "\n".join(parts))


def index_result_page(library_id, status, duration):
    """The page after a rebuild: the same fields as the status page, plus the elapsed time."""
    base = f"/page/libraries/{escape(library_id)}"
    parts = ['<section class="index">', "<h1>索引已重建</h1>", *_index_fields(status, duration)]
    parts += [
        f'<p><a class="back" href="{base}">回到库</a></p>',
        "</section>",
    ]
    return document("索引已重建", "\n".join(parts))


_WIKI_ACTION = {"create": "新增", "update": "更新", "remove": "建议移除"}


def _wiki_review_url(batch, network_id, selected_at, path=None):
    base = f"/page/networks/{quote(network_id, safe='')}" if network_id else "/page"
    library_id = quote(batch["library_id"], safe="")
    url = f"{base}/libraries/{library_id}/wiki-changes/{quote(batch['change_id'], safe='')}"
    query = {key: value for key, value in (("path", path), ("selected_at", selected_at)) if value is not None}
    return f"{url}?{urlencode(query)}" if query else url


def _wiki_progress(progress, names, published):
    states = {"pending": "待审", "approved": "全体已批准，等待发布", "rejected": "已拒绝"}
    status = "已发布" if published else f"未正式发布 · {states[progress['status']]}"
    parts = [f"<p>{status}</p>", "<ul>"]
    members = list(progress["selected_at"])
    refused = progress["rejected_by"]
    if refused and refused not in members:
        members.append(refused)
    for member in members:
        if member == refused:
            decision = f"已拒绝：{progress['reason']}"
        elif member in progress["approved"]:
            decision = "已批准"
        elif member in progress["waiting"]:
            decision = "待批"
        else:
            decision = "未投票"
        parts.append(f"<li>{escape(names.get(member, member))}：{escape(decision)}</li>")
    parts.append("</ul>")
    return "".join(parts)


def _article_version(item):
    return sha256(item["text"].encode()).hexdigest() if item["text"] is not None else item["base_sha256"]


def _wiki_decision_forms(batch, progress, network_id):
    if not network_id or batch.get("published") or progress["status"] == "rejected":
        return ""
    waiting = network_id in progress["waiting"]
    if not waiting and progress["status"] != "approved":
        return ""
    action = escape(_wiki_review_url(batch, network_id, None))
    selected = escape(progress["selected_at"][network_id])
    form = (
        f'<form method="post" action="{action}" class="form">'
        f'<input type="hidden" name="selected_at" value="{selected}">'
    )
    label = "批准整批" if waiting else "重试整批发布"
    approve = form + f'<button type="submit" name="decision" value="approve">{label}</button></form>'
    if not waiting:
        return approve
    return (
        approve
        + form
        + '<label>拒绝原因 <input name="reason" maxlength="1000" required></label>'
        + '<button type="submit" name="decision" value="reject">拒绝整批</button></form>'
    )


def wiki_batch_section(review, network_id=None, release=None):
    batch, progress, names = review
    since = progress["selected_at"].get(network_id)
    url = _wiki_review_url(batch, network_id, since)
    parts = [
        '<section class="wiki-batch">',
        f"<h3>{_link('Wiki 变更批次 ' + batch['change_id'], url)}</h3>",
        _wiki_progress(progress, names, batch.get("published")),
        _wiki_release_states(batch, progress, names, release),
        f"<details><summary>变更清单（{len(batch['items'])} 篇）</summary><ul>",
    ]
    for item in batch["items"]:
        href = _wiki_review_url(batch, network_id, since, item["path"])
        parts.append(
            f"<li>{_WIKI_ACTION[item['action']]} · {_link(item['path'], href)}"
            f" · 文章版本 <code>{escape(_article_version(item))}</code></li>"
        )
    parts.extend(("</ul></details>", _wiki_decision_forms(batch, progress, network_id)))
    return "".join(parts) + "</section>"


def _wiki_release_states(batch, progress, names, release):
    """Per network: the released commit and, item by item, the network's index state (issue #544).

    The item states come from the index service's judgement against the released texts: an
    entry that still holds an earlier version reads as waiting, never as indexed (rework).
    """
    if not release:
        return ""
    states = {
        "unchanged": "未变化 · 已索引",
        "waiting": "待同步",
        "pending": "同步中",
        "waiting-removal": "待移除",
        "removed": "已移除",
        "failed": "同步失败",
        "missing": "待同步",
        "unavailable": "索引不可用",
    }
    actions = {"create": "新增", "update": "改写", "remove": "移除"}
    parts = []
    for member, items in release["networks"].items():
        parts.append("<div class='wiki-release'>")
        parts.append(
            "<p>已发布 · 提交 <code>"
            + escape(str(release["published"]["commit"]))
            + "</code> · "
            + escape(names.get(member, member))
            + "</p><ul>"
        )
        if not items:
            parts.append("<li>索引未配置，无法呈现同步状态</li>")
        for entry in items:
            if entry["state"] == "unavailable":
                parts.append(f"<li>{escape(entry.get('error') or '索引不可用')}</li>")
                continue
            label = escape(entry["path"])
            if entry["state"] == "failed":
                text = states["failed"] + "：" + escape(entry.get("error") or "")
            else:
                text = states[entry["state"]]
            parts.append(f"<li>{escape(actions[entry['action']])} · {label}：{text}</li>")
        parts.append("</ul>")
        if any(
            entry["state"] in {"failed", "waiting", "waiting-removal", "pending", "missing"}
            for entry in items
        ):
            parts.append(
                f'<form method="post" action="/page/networks/{escape(member)}/wiki-sync">'
                f'<input type="hidden" name="library_id" value="{escape(batch["library_id"])}">'
                f'<input type="hidden" name="change_id" value="{escape(batch["change_id"])}">'
                '<button type="submit">重试未完成的同步</button></form>'
            )
        parts.append("</div>")
    return "".join(parts)


def _wiki_article_snapshot(path, text):
    if text is None:
        return "<p>无此版本</p>"
    try:
        article = parse_article(text, posixpath.dirname(path))
    except (FrontmatterError, CitationError):
        return f"<pre>{escape(text)}</pre>"
    citations = "".join(
        f"<li>{escape(c.key)} · {escape(c.path)} L{c.start_line}–{c.end_line}：{escape(c.quote)}</li>"
        for c in article.citations
    )
    relations = "".join(
        f"<li>{escape(row.get('subject', ''))} · {escape(row.get('verb', ''))} · "
        f"{escape(row.get('object', ''))}（{escape(row.get('evidence', ''))}）</li>"
        for row in (article.frontmatter.get("lore_relations") or [])
        if isinstance(row, dict)
    )
    return (
        f"<pre>{escape(article.body)}</pre><h4>引文</h4><ul>{citations}</ul>"
        f"<h4>主要关系</h4><ul>{relations}</ul>"
    )


def wiki_review_page(review, network_id, item, release=None):
    batch, progress, names = review
    if item is None:
        return document("Wiki 整批预览", wiki_batch_section(review, network_id, release))
    path = item["path"]
    return document(
        "Wiki 文章预览",
        "".join(
            [
                f"<h1>{escape(path)}</h1>",
                _link(
                    "返回整批", _wiki_review_url(batch, network_id, progress["selected_at"].get(network_id))
                ),
                f"<p>批次版本：{escape(batch['change_id'])} · {_WIKI_ACTION[item['action']]}</p>",
                _wiki_progress(progress, names, batch.get("published")),
                _wiki_release_states(batch, progress, names, release),
                f"<h2>编译时的已发布版本</h2><code>{escape(item['base_sha256'] or '无')}</code>",
                _wiki_article_snapshot(path, item["before"]),
                "<h2>候选版本</h2>",
                "<p>建议移除这篇文章</p>"
                if item["text"] is None
                else f"<code>{escape(_article_version(item))}</code>"
                + _wiki_article_snapshot(path, item["text"]),
            ]
        ),
    )


def compile_result_page(library_id, report, *, review=None):
    """The result of a compile: status, counts, why an article was not accepted, elapsed time and
    whether the search index was updated."""
    library_href = f"/page/libraries/{escape(library_id)}"
    status = report.get("status") or ""
    articles = report.get("articles") or []
    parts = [
        '<section class="compile-result">',
        "<h1>编译结果</h1>",
        f'<p class="compile-status">状态：{escape(status)}</p>',
        f'<p class="compile-scope">范围：{"全量" if report.get("scope") == "all" else "增量"}</p>',
        f'<p class="compile-written">写了 {len(articles)} 篇</p>',
    ]
    if report.get("wiki_changes"):
        if review:
            parts.append(wiki_batch_section(review))
        elif report["change_id"]:
            parts.append(f"<p>变更批次：{escape(report['change_id'])}（编译时未发布）</p>")
        states = {"pending": "待审", "unchanged": "无变化", "rejected": "已拒绝"}
        listed = [c for c in report["wiki_changes"] if not review or c["status"] == "unchanged"]
        parts.append('<ul class="wiki-changes">')
        for change in listed:
            action = "建议移除" if change["action"] == "remove" else ""
            parts.append(f"<li>{escape(change['slug'])}：{action}{states[change['status']]}</li>")
        parts.append("</ul>")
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
            reasons = "；".join(error_text(error) for error in item.get("errors") or [])
            parts.append(f'<li><span class="slug">{escape(item.get("slug"))}</span>：{escape(reasons)}</li>')
        for item in skipped:
            parts.append(
                f'<li><span class="slug">{escape(item.get("slug"))}</span>：'
                f"{escape(item.get('code'))}（{escape(item.get('path'))}）</li>"
            )
        for error in plan_errors:
            parts.append(f"<li>{escape(error_text(error))}</li>")
        parts.append("</ul>")
    survey = report.get("survey") or {}
    parts.append(f'<p class="compile-uncovered">没覆盖的来源：{int(survey.get("uncovered") or 0)} 份</p>')
    duration = report.get("duration_s")
    parts.append(
        f'<p class="compile-duration">用了 {escape(duration if duration is not None else "未知")} 秒</p>'
    )
    index_status = report.get("index_status")
    if report.get("index_error") or index_status == "failed":
        reason = report.get("index_error")
        index_text = f"失败：{reason}" if reason else "失败"
    elif index_status == "updated":
        index_text = "已更新"
    else:
        index_text = "没执行"
    parts.append(f'<p class="compile-index">检索索引：{escape(index_text)}</p>')
    parts.append(f'<p><a class="back" href="{library_href}">回到库</a></p>')
    parts.append("</section>")
    return document("编译结果", "\n".join(parts))


def _references_html(references, library_titles, default_library_id=None):
    """The references of an answer, each linked back to the lines of the original source."""
    if not references:
        return '<p class="empty">没有出处。</p>'
    parts = ['<ul class="references">']
    for reference in references:
        library_id = default_library_id or reference.get("library_id") or ""
        library_title = library_titles.get(library_id, "")
        path = reference.get("path") or ""
        start = reference.get("start_line")
        end = reference.get("end_line")
        href = view_url(library_id, path, start=start, end=end) if library_id else ""
        if href and reference.get("file_line_start") is not None:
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
        title_html = _link(title, href) if href else escape(title)
        where = f"{escape(library_title)} · " if library_title else ""
        parts.append(
            '<li class="reference">'
            f'<p class="reference-where">{where}{title_html}{badge} · {escape(lines + page_text)}</p>'
            f'<pre class="reference-text">{escape(reference.get("text") or "")}</pre>'
            "</li>"
        )
    parts.append("</ul>")
    return "\n".join(parts)


def _articles_html(articles, library_titles, default_library_id=None, *, show_library=False):
    """The Wiki articles an answer used, linked to their library pages."""
    if not articles:
        return ""
    parts = ["<h2>用到的文章</h2>", '<ul class="used-articles">']
    for article in articles:
        library_id = default_library_id or article.get("library_id") or ""
        path = article.get("path") or ""
        title = article.get("title") or path
        href = view_url(library_id, path) if library_id else ""
        title_html = _link(title, href) if href else escape(title)
        prefix = ""
        if show_library:
            library_title = library_titles.get(library_id, "")
            if library_title:
                prefix = f"{escape(library_title)} · "
        parts.append(f"<li>{prefix}{title_html}</li>")
    parts.append("</ul>")
    return "\n".join(parts)


def ask_result_page(library_id, library_title, body):
    """The result of an ask: question, answer, references and the articles used."""
    status = body.get("grounding_status") or ""
    label = ANSWER_STATUS.get(status, status)
    titles = {library_id: library_title}
    parts = [
        '<section class="ask-result">',
        "<h1>提问结果</h1>",
        f'<p class="question">问题：{escape(body.get("question") or "")}</p>',
        f'<p class="answer-status {escape(status)}">{escape(label)}</p>',
        f'<div class="answer markdown">{render.markdown_html(body.get("answer") or "")}</div>',
        "<h2>出处</h2>",
        _references_html(body.get("references") or [], titles, library_id),
        _articles_html(body.get("articles") or [], titles, library_id),
    ]
    if body.get("run_id"):
        parts.append(f'<p class="run-id">处理记录：{escape(body["run_id"])}</p>')
    parts.append(f'<p><a class="back" href="/page/libraries/{escape(library_id)}">回到库</a></p>')
    parts.append("</section>")
    return document("提问结果", "\n".join(parts))


def _hit_head(library_id, hit):
    """The head of one hit: the layer label, the title linked, the category, the day, the flag."""
    info = hit.get("document") or {}
    refs = hit.get("source_refs") or []
    if hit.get("layer") == "wiki":
        filename = info.get("filename") or ""
        label = "文章"
        title_href = view_url(library_id, filename) if filename else None
    else:
        label, title_href = "原文", None
        if refs:
            first = refs[0]
            title_href = view_url(
                library_id, first.get("path") or "", start=first.get("start_line"), end=first.get("end_line")
            )
            if first.get("file_line_start") is not None:
                title_href += f"#L{first['file_line_start']}"
    title = hit.get("title") or info.get("filename") or ""
    title_html = _link(title, title_href) if title_href else escape(title)
    meta = "　".join(escape(text) for text in (hit.get("category"), hit.get("updated")) if text)
    badge = '<span class="badge needs-recompile">待重写</span>' if hit.get("needs_recompile") else ""
    head = f'<p class="hit-head"><span class="hit-layer">{label}</span>　{title_html}'
    if meta:
        head += f"　{meta}"
    if badge:
        head += f"　{badge}"
    return head + "</p>"


def _hit_refs(library_id, hit):
    """The source references of one hit, drawn as ``ask_result_page`` draws its references."""
    refs = hit.get("source_refs") or []
    if not refs:
        return '<p class="hit-no-source">没有对得上的出处</p>'
    parts = ['<ul class="hit-refs">']
    for reference in refs:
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
            '<li class="hit-ref">'
            f'<p class="hit-ref-where">{_link(title, href)}{badge} · {escape(lines + page_text)}</p>'
            f'<pre class="hit-ref-text">{escape(reference.get("text") or "")}</pre>'
            "</li>"
        )
    parts.append("</ul>")
    return "\n".join(parts)


def search_page(library_id):
    """The page that holds only the search form of one library."""
    base = f"/page/libraries/{escape(library_id)}"
    content = (
        '<section class="search-page">\n'
        "<h1>检索</h1>\n"
        f"{_search_form(f'{base}/search', 'search-waiting')}\n"
        f'<p class="back-row">{_link("回到库", base)}</p>\n'
        "</section>"
    )
    return document("检索", content)


def search_result_page(library_id, body):
    """The result of a search: the words asked, the words looked up, each hit with its sources."""
    base = f"/page/libraries/{escape(library_id)}"
    hits = body.get("hits") or []
    queries = body.get("queries") or []
    parts = [
        '<section class="search-result">',
        "<h1>检索结果</h1>",
        f'<p class="search-query">检索词：{escape(body.get("query") or "")}</p>',
        f'<p class="search-queries">实际查的词：{escape("、".join(str(word) for word in queries))}</p>',
        f'<p class="search-count">找到 {len(hits)} 条</p>',
    ]
    if body.get("qmd_unavailable"):
        parts.append('<p class="fallback-note qmd-unavailable">QMD 不可用，这次检索回退了。</p>')
    else:
        if body.get("fallback"):
            parts.append('<p class="fallback-note">文章里没找到对得上原文的，改在原文里找了。</p>')
        if body.get("index_missing"):
            parts.append('<p class="fallback-note index-missing">索引还没建过，这次先建了再查。</p>')
    for hit in hits:
        parts.append(
            '<article class="hit">\n'
            + _hit_head(library_id, hit)
            + f'\n<pre class="hit-snippet">{escape(hit.get("snippet") or "")}</pre>\n'
            + "<h3>出处</h3>\n"
            + _hit_refs(library_id, hit)
            + "\n</article>"
        )
    if body.get("run_id"):
        parts.append(f'<p class="run-id">处理记录：{escape(body["run_id"])}</p>')
    parts.append(
        "<h2>再查一次</h2>\n"
        + _search_form(f"{base}/search", "search-again-waiting", query=body.get("query") or "")
    )
    parts.append(f'<p class="back-row">{_link("回到库", base)}</p>')
    parts.append("</section>")
    return document("检索结果", "\n".join(parts))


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


# -- knowledge networks (issue #359) -------------------------------------------------------


JOINED_VIA_TEXT = {"direct-upload": "本网直接上传", "library": "从已有库加入"}


def _network_source_details(mapping, labels, prefix):
    """How one source joined this network, which library holds its original, its file and version."""
    library_id = mapping["library_id"]
    library_label = labels.get(library_id, library_id)
    path = mapping["path"]
    title = mapping.get("title") or path
    filename = mapping.get("filename") or path.rsplit("/", 1)[-1]
    via = mapping.get("joined_via")
    via_css = via if via in JOINED_VIA_TEXT else "unknown"
    via_text = JOINED_VIA_TEXT.get(via, via or "未知")
    view_href = view_url(library_id, path)
    locate = _link("查看原文", view_href, css="source-locate")
    if isinstance(filename, str) and filename.lower().endswith(".pdf"):
        original_href = (
            f"/page/libraries/{escape(library_id)}/sources/{escape(mapping['source_id'])}/original"
        )
        locate += "　" + _link("下载原件", original_href, css="download")
    progress_text = ""
    if progress := mapping.get("vote_progress"):
        waiting = progress["waiting"]
        total = progress["total"]
        pending_names = "、".join(escape(name) for name in waiting)
        progress_text = f'<p class="vote-progress">已批准 {total - len(waiting)}/{total}'
        if waiting:
            progress_text += f" · 待批知识网 {pending_names}"
        progress_text += "</p>"
    return (
        f"<h3>{_link(title, view_href)}</h3>\n"
        f'<p class="{prefix}-path source-path">{escape(path)}</p>\n'
        f'<p class="{prefix}-file source-file">文件：{escape(filename)}</p>\n'
        f'<p class="{prefix}-library source-library">实际库：'
        f"{_link(library_label, f'/page/libraries/{escape(library_id)}')}</p>\n"
        f'<p class="{prefix}-origin source-origin joined-via-{via_css}">'
        f"加入方式：{escape(via_text)}</p>\n"
        f'<p class="{prefix}-version source-version">来源版本 {escape(mapping["version"])}</p>\n'
        f'<p class="{prefix}-locate source-locate">原文定位：{locate}</p>'
        f"{progress_text}"
    )


def _network_source_links(sources, labels):
    """The links of the provenance of a graph node or relation, back to the original library."""
    links = []
    for source in sources:
        library_id = source["library_id"]
        label = labels.get(library_id, library_id)
        if source["kind"] == "relations":
            href = f"/page/libraries/{escape(library_id)}/relations"
            text = f"{label} · 关系"
        else:
            href = view_url(library_id, source["path"])
            filename = source["path"].rsplit("/", 1)[-1]
            text = f"{label} · {filename}"
        links.append(_link(text, href))
    return "；".join(links) if links else "没有出处"


def _graph_href(network_id, *, nodes=None, node=None, neighbors=None):
    query = {}
    if nodes is not None:
        query["nodes"] = str(nodes)
    if node is not None:
        query["node"] = node
    if neighbors is not None:
        query["neighbors"] = str(neighbors)
    suffix = f"?{urlencode(query)}" if query else ""
    return f"/page/networks/{escape(network_id)}/graph{suffix}"


def _node_anchor(node_id):
    return "node-" + quote(node_id, safe="")


def networks_page(networks):
    """The knowledge networks: one row each, and the form that makes a new one."""
    rows = []
    for network in networks:
        href = f"/page/networks/{escape(network['id'])}"
        rows.append(
            f'<li class="network"><h2>{_link(network["name"], href)}</h2>'
            f'<p class="network-id">{escape(network["id"])}</p></li>'
        )
    listing = (
        '<p class="empty">还没有知识网。</p>'
        if not rows
        else '<ul class="networks">\n' + "\n".join(rows) + "\n</ul>"
    )
    create_form = (
        '<section class="create-network">\n<h2>新建知识网</h2>\n'
        '<form method="post" action="/page/networks" class="form" data-waiting="#network-waiting">\n'
        '<label>名字 <input type="text" name="name" required></label>\n'
        '<button type="submit">新建知识网</button>\n'
        '<span id="network-waiting" class="waiting"></span>\n'
        "</form>\n"
        '<p class="form-note">知识网从个人库里选库；第一次选入时，库中已有来源直接纳入，'
        "之后新增的来源要先批准。</p>\n"
        "</section>"
    )
    return document(
        "知识网",
        f"<h1>知识网</h1>\n{listing}\n{create_form}",
    )


def _network_index_summary(status, index_error=None):
    if index_error is not None:
        return f'<p class="error index-error">LightRAG 未配置：{escape(index_error)}</p>'
    build = status.get("latest_build")
    if build is None:
        return '<p class="index-state empty">还没有重建过索引。</p>'
    if build["status"] == "succeeded" and status.get("state") == "ready":
        state = '<p class="index-state ready">索引已就绪</p>'
    elif build["status"] == "failed":
        state = '<p class="index-state failed">上次重建失败</p>'
    elif build["status"] == "running":
        state = '<p class="index-state running">索引正在重建，完成后再查看。</p>'
    else:
        state = f'<p class="index-state running">索引状态：{escape(build["status"])}</p>'
    lines = [
        state,
        f'<p class="index-generation">第 {escape(build["generation"])} 版</p>',
        '<p class="index-documents">文档：成功 '
        f"{escape(build['documents_succeeded'])}/{escape(build['documents_total'])}，"
        f"失败 {escape(build['documents_failed'])}</p>",
    ]
    if build.get("finished_at"):
        lines.append(f'<p class="index-finished">上次完成：{escape(build["finished_at"])}</p>')
    if build.get("error"):
        lines.append(f'<p class="error index-error">失败原因：{escape(build["error"])}</p>')
    skipped = build.get("skipped") or []
    if skipped:
        reasons = "、".join(
            f"{escape(str(item.get('kind') or ''))} {escape(str(item.get('path') or ''))}（"
            f"{escape(str(item.get('reason') or ''))}）"
            for item in skipped
            if isinstance(item, dict)
        )
        lines.append(f'<p class="index-skipped">跳过的内容：{reasons}</p>')
    return "\n".join(lines)


def _network_upload_feedback(feedback):
    if not feedback:
        return ""
    link = _link(f"打开个人库：{feedback['label']}", f"/page/libraries/{feedback['library_id']}")
    if feedback["status"] == "approved":
        text = f"文件已在库中（未重复写入），且本知识网已批准；本次没有新建待审项。{link}"
    elif feedback["status"] == "rejected":
        text = f"文件已在库中（未重复写入），该来源已被知识网拒绝，不再进入待审或索引。{link}"
    elif feedback["saved"]:
        text = (
            "上传成功：文件已保存到上传库并登记为待审，当前尚不可检索；批准后才会计入索引，"
            f"所有关联知识网批准后自动增量更新。{link}"
        )
    else:
        text = f"文件已在库中（未重复写入），待审项已存在，当前尚不可检索。{link}"
    return f'<p class="notice network-upload-feedback">{text}</p>'


def _network_upload_section(base, feedback):
    options = "".join(f'<option value="{escape(kind)}">{escape(kind)}</option>' for kind in RAW_TYPES)
    return (
        '<section class="network-upload" id="network-upload">\n<h2>上传来源</h2>\n'
        f"{_network_upload_feedback(feedback)}\n"
        f'<form method="post" action="{base}/upload" enctype="multipart/form-data" '
        'data-waiting="#network-upload-waiting">\n'
        '<input type="file" name="file" required>\n'
        '<label>目录 <select name="type">\n'
        '<option value="">按扩展名自动</option>\n'
        f"{options}\n</select></label>\n"
        '<label>有效期从 <input type="date" name="valid_from"></label>\n'
        '<label>有效期到（含当天） <input type="date" name="valid_until"></label>\n'
        '<label>原因 <input type="text" name="reason" maxlength="500"></label>\n'
        '<button type="submit">上传</button>\n'
        '<span id="network-upload-waiting" class="waiting"></span>\n'
        '<p class="form-note">文件保存到本知识网的上传库（首次有效上传时创建并绑定，不由客户端'
        "指定库）；上传成功后只登记待审，当前尚不可检索，所有关联知识网批准后才会自动更新索引。"
        "</p>\n"
        "</form>\n</section>"
    )


def network_remove_confirm_page(network, library_id, label):
    """The confirmation of removing one ordinary associated library (issue #465): what happens
    to the network, the originals and the other networks, the confirm form and the way back."""
    base = f"/page/networks/{escape(network['id'])}"
    content = (
        f"<h1>解除关联：{escape(label)}</h1>\n"
        f'<p class="network-id">知识网：{_link(network["name"], base)}</p>\n'
        '<section class="remove-confirm">\n'
        '<ul class="remove-warning">\n'
        "<li>这个库不再出现在本知识网，本网索引里它的副本会被逐项清理。</li>\n"
        "<li>不会删除个人库里的原件，也不影响其他知识网对这个库的关联。</li>\n"
        "</ul>\n"
        f'<form method="post" action="{base}/libraries/{escape(library_id)}/remove" class="form" '
        'data-waiting="#network-remove-waiting">\n'
        '<label><input type="checkbox" name="confirm" value="yes" required> '
        "我确认解除这个库与本网的关联</label>\n"
        '<button type="submit">确认解除关联</button>\n'
        '<span id="network-remove-waiting" class="waiting"></span>\n'
        "</form>\n"
        f'<p class="back-row">{_link("取消，回到知识网", base)}</p>\n'
        "</section>"
    )
    return document(f"解除关联：{label}", content)


def _network_removed_section(base, feedback):
    """The cleanup outcome of a removed library: per-item state, durations and a retry form."""
    if feedback is None:
        return ""
    label = feedback["label"]
    if feedback.get("outcome") == "none" and not feedback["documents"]:
        return (
            '<section class="network-removed">\n<h2>解除关联</h2>\n'
            f'<p class="empty">{escape(label)} 不在本网络的关联里，没有改动。</p>\n</section>'
        )
    documents = feedback["documents"]
    if not documents:
        return ""
    deleted = [one for one in documents if one["deleted_at"] is not None]
    failed = [one for one in documents if one["deleted_at"] is None and one["cleanup_error"]]
    waiting = [one for one in documents if one["deleted_at"] is None and not one["cleanup_error"]]
    elapsed = sum(one["cleanup_ms"] or 0 for one in deleted)
    lines = [
        f'<p class="removed-summary">索引副本清理：已清理 {escape(len(deleted))}/'
        f"{escape(len(documents))}，耗时合计 {escape(elapsed)} ms。</p>"
    ]
    for one in failed:
        lines.append(
            '<p class="removed-failed">清理失败：'
            f"{escape(one['path'])}（{escape(one['cleanup_error'])}，"
            f"{escape(one['cleanup_ms'])} ms）</p>"
        )
    if waiting:
        lines.append(f'<p class="removed-waiting">还有 {escape(len(waiting))} 项待清理。</p>')
    if failed or waiting:
        lines.append(
            f'<form method="post" action="{base}/cleanup" class="form">\n'
            f'<input type="hidden" name="library_id" value="{escape(feedback["library_id"])}">\n'
            '<button type="submit">重试未清理的项</button>\n'
            "</form>"
        )
    else:
        lines.append('<p class="removed-done">清理完成，本网的检索不会再出现它的内容。</p>')
    return (
        '<section class="network-removed">\n<h2>已解除关联：'
        f"{escape(label)}</h2>\n" + "\n".join(lines) + "\n</section>"
    )


def network_page(
    network,
    labels,
    selected,
    choices,
    pending,
    status,
    *,
    approved=(),
    wiki_reviews=(),
    index_error=None,
    upload_feedback=None,
    remove_feedback=None,
):
    """The management page of one knowledge network: its libraries, pending sources, the index
    state and the form that goes to the home page to search this network."""
    network_id = network["id"]
    base = f"/page/networks/{escape(network_id)}"
    search = (
        '<section class="network-search">\n<h2>检索</h2>\n'
        '<form method="get" action="/" class="form">\n'
        f'<input type="hidden" name="network" value="{escape(network_id)}">\n'
        '<label>检索词 <input type="text" name="query" required></label>\n'
        '<button type="submit">去首页检索</button>\n'
        "</form>\n"
        '<p class="form-note">只在这里放一个入口；检索在首页进行，并预选这个知识网。</p>\n'
        "</section>"
    )
    library_rows = []
    for library in selected:
        if library.get("is_default"):
            default_badge = (
                ' <span class="badge default-upload">默认上传库</span>'
                ' <span class="default-upload-fixed">默认上传库，不能解除关联</span>'
            )
            remove_entry = ""
        else:
            default_badge = ""
            remove_entry = (
                f' <a class="library-remove" href="{base}/libraries/'
                f'{escape(library["library_id"])}/remove">解除关联</a>'
            )
        library_rows.append(
            '<li class="network-library">'
            f'<span class="library-title">{escape(library["label"])}</span> '
            f'<span class="badge approved">已批准 {escape(library["approved"])} 篇</span> '
            f'<span class="badge pending">待审 {escape(library["pending"])} 篇</span>'
            f"{default_badge}{remove_entry}"
            "</li>"
        )
    libraries_listing = (
        '<p class="empty">还没有选库。</p>'
        if not library_rows
        else '<ul class="network-libraries">\n' + "\n".join(library_rows) + "\n</ul>"
    )
    default_library = next((library for library in selected if library.get("is_default")), None)
    if default_library is None:
        default_line = '<p class="default-upload-library empty">本网络还没有默认上传库。</p>'
    else:
        href = f"/page/libraries/{escape(default_library['library_id'])}"
        default_line = (
            '<p class="default-upload-library">本网络的默认上传库：'
            f"{_link(default_library['label'], href)}</p>"
        )
    if choices:
        options = "\n".join(
            f'<option value="{escape(choice["id"])}">'
            f"{escape(choice['title'])}（{escape(choice['name'])}）</option>"
            for choice in choices
        )
        add_library = (
            f'<form method="post" action="{base}/libraries" class="form">\n'
            f'<label>个人库 <select name="library_id">\n{options}\n</select></label>\n'
            '<button type="submit">加入知识网</button>\n'
            "</form>"
        )
    else:
        add_library = (
            '<p class="empty">没有可以加入的个人库。</p>'
            f'<p class="back-row">{_link("去个人库列表", "/page/libraries")}</p>'
        )
    refresh = (
        f'<form method="post" action="{base}/refresh" class="form">\n'
        '<button type="submit">刷新待审来源</button>\n'
        "</form>"
        if selected
        else ""
    )
    pending_rows = []
    for mapping in pending:
        fields = (
            f'<input type="hidden" name="library_id" value="{escape(mapping["library_id"])}">\n'
            f'<input type="hidden" name="source_id" value="{escape(mapping["source_id"])}">\n'
            f'<input type="hidden" name="version" value="{escape(mapping["version"])}">\n'
        )
        pending_rows.append(
            '<li class="pending-source">'
            f"{_network_source_details(mapping, labels, 'pending')}\n"
            f'<p class="pending-summary">{escape(mapping.get("summary") or "（没有摘要）")}</p>\n'
            f'<form method="post" action="{base}/approve" class="form">\n'
            f"{fields}"
            '<button type="submit">批准</button>\n'
            "</form>"
            '<details class="source-reject"><summary>拒绝此资料</summary>'
            f'<form method="post" action="{base}/reject" class="form">{fields}'
            '<label>拒绝原因 <textarea name="reason" maxlength="1000" required></textarea></label>'
            "<p>拒绝后，此资料在所有关联知识网的审批都会结束。个人库保留原件和原因。</p>"
            f'<button type="submit">确认拒绝</button>　{_link("取消", base)}'
            "</form></details></li>"
        )
    pending_section = (
        f'<section class="network-pending">\n<h2>待审来源（{len(pending)}）</h2>\n'
        + (
            '<p class="empty">没有待审来源。</p>'
            if not pending_rows
            else '<ul class="pending-list">\n' + "\n".join(pending_rows) + "\n</ul>"
        )
        + "\n</section>"
    )
    update_labels = {
        "pending_votes": "本网已批准，等待其他知识网批准",
        "waiting": "全部已批准，待入索引",
        "processing": "全部已批准，原文索引处理中",
        "indexed": "原文已入索引，可查询。关联 Wiki 和关系的更新结果尚未单独记录。",
        "failed": "全部已批准，原文索引更新失败",
    }
    approved_rows = []
    for mapping in approved:
        details = _network_source_details(mapping, labels, "approved")
        state = mapping.get("index_update")
        if state:
            details += f'<p class="source-index-state">{update_labels[state]}</p>'
            if state == "failed" and (error := mapping.get("index_error")):
                details += f'<p class="error source-index-error">失败原因：{escape(error)}</p>'
            if state in ("waiting", "processing", "failed") and index_error is None:
                details += (
                    f'<form method="post" action="{base}/retry-source" class="form">'
                    f'<input type="hidden" name="library_id" value="{escape(mapping["library_id"])}">'
                    f'<input type="hidden" name="source_id" value="{escape(mapping["source_id"])}">'
                    f'<input type="hidden" name="version" value="{escape(mapping["version"])}">'
                    '<button type="submit">重试此项索引</button></form>'
                )
        approved_rows.append(f'<li class="approved-source">{details}</li>')
    approved_section = (
        f'<section class="network-approved">\n<h2>已批准来源（{len(approved_rows)}）</h2>\n'
        + (
            '<p class="empty">没有已批准来源。</p>'
            if not approved_rows
            else '<ul class="approved-list">\n' + "\n".join(approved_rows) + "\n</ul>"
        )
        + "\n</section>"
    )
    rebuild = ""
    if index_error is None:
        rebuild = (
            f'<form method="post" action="{base}/rebuild" class="form" '
            'data-waiting="#network-rebuild-waiting">\n'
            '<button type="submit">重建 / 更新索引</button>\n'
            '<span id="network-rebuild-waiting" class="waiting"></span>\n'
            "</form>"
        )
    batches = "".join(wiki_batch_section(review, network_id, release) for review, release in wiki_reviews)
    content = (
        f"<h1>知识网：{escape(network['name'])}</h1>\n"
        f'<p class="network-id">编号：{escape(network_id)}</p>\n'
        f'<p class="back-row">{_link("回到知识网列表", "/page/networks")}　'
        f"{_link('查看图谱', f'{base}/graph')}</p>\n"
        f"{search}\n"
        '<section class="network-libraries-section">\n<h2>关联库</h2>\n'
        f"{libraries_listing}\n{default_line}\n{add_library}\n{refresh}\n</section>\n"
        f"{_network_upload_section(base, upload_feedback)}\n"
        f"{_network_removed_section(base, remove_feedback)}\n"
        f"{pending_section}\n"
        f"{batches}\n"
        f"{approved_section}\n"
        '<section class="network-index">\n<h2>索引更新</h2>\n'
        f"{_network_index_summary(status, index_error)}\n{rebuild}\n</section>"
    )
    return document(f"知识网：{network['name']}", content)


def network_graph_page(
    data,
    *,
    node_limit=NODE_PAGE,
    expanded=None,
    neighbor_limit=NEIGHBOR_PAGE,
):
    """The graph of one knowledge network: the index state, then the nodes and their adjacent
    relations, limited at first and expanded by links."""
    network = data["network"]
    network_id = network["id"]
    base = f"/page/networks/{escape(network_id)}"
    labels = data.get("labels") or {}
    parts = [
        '<section class="network-graph">',
        f"<h1>知识网图谱：{escape(network['name'])}</h1>",
        f'<p class="back-row">{_link("回到知识网管理页", base)}　'
        f"{_link('回到知识网列表', '/page/networks')}</p>",
        '<section class="network-index">\n<h2>索引状态</h2>',
        _network_index_summary(data["status"], data.get("index_error")),
        "</section>",
    ]
    state = data["state"]
    if state == "empty":
        why = data.get("why")
        if why == "not-built":
            parts.append('<p class="graph-state empty">还没有重建过索引，图谱里还没有内容。</p>')
        else:
            parts.append('<p class="graph-state empty">索引已就绪，但还没有可显示的节点。</p>')
    elif state == "running":
        parts.append('<p class="graph-state running">索引正在重建，完成后再查看图谱。</p>')
    elif state == "failed":
        why = data.get("why")
        build = data["status"].get("latest_build") or {}
        if why == "build":
            error = build.get("error") or "没有记录原因"
            parts.append(f'<p class="graph-state failed">上次重建失败：{escape(error)}</p>')
        else:
            detail = data.get("detail") or ""
            parts.append(
                f'<p class="graph-state failed">索引可能已就绪，但读取图谱失败：{escape(detail)}</p>'
            )
    else:
        graph = data["graph"]
        nodes = graph["nodes"]
        names = graph["names"]
        adjacency = graph["adjacency"]
        shown = nodes[:node_limit]
        displayed = {node["id"] for node in shown}
        if graph.get("truncated"):
            parts.append('<p class="graph-note">LightRAG 返回的图被截断，这里只显示其中一部分。</p>')
        parts.append('<p class="graph-state ready">图谱已就绪</p>')
        cards = []
        for node in shown:
            node_id = node["id"]
            anchor = _node_anchor(node_id)
            incident = adjacency.get(node_id, [])
            is_expanded = expanded == node_id
            limit = neighbor_limit if is_expanded else NEIGHBOR_PAGE
            visible_edges = incident[:limit]
            edge_rows = []
            for edge in visible_edges:
                neighbor_id = edge["target"] if edge["source"] == node_id else edge["source"]
                neighbor_name = names.get(neighbor_id, neighbor_id)
                if neighbor_id in displayed:
                    neighbor = _link(neighbor_name, "#" + _node_anchor(neighbor_id))
                else:
                    neighbor = f'<span class="node-name">{escape(neighbor_name)}</span>'
                relation = edge["description"] or edge["keywords"] or "（没有说明）"
                edge_rows.append(
                    '<li class="graph-edge">'
                    f'<span class="edge-neighbor">{neighbor}</span>'
                    f'<span class="edge-relation">{escape(relation)}</span>'
                    '<span class="edge-sources">出处：'
                    f"{_network_source_links(edge['sources'], labels)}</span>"
                    "</li>"
                )
            labels_html = "".join(
                f'<span class="badge label">{escape(label)}</span>' for label in node["labels"]
            )
            description = (
                f'<p class="graph-description">{escape(node["description"])}</p>'
                if node["description"]
                else ""
            )
            controls = []
            next_limit = min(len(incident), limit + NEIGHBOR_PAGE, MOST_PAGE)
            if len(incident) > limit:
                if next_limit > limit:
                    controls.append(
                        _link(
                            f"展开更多相邻节点（还剩 {len(incident) - limit} 个）",
                            _graph_href(
                                network_id,
                                nodes=node_limit,
                                node=node_id,
                                neighbors=next_limit,
                            ),
                            css="graph-expand",
                        )
                    )
                else:
                    controls.append(f'<span class="graph-cap">最多显示前 {MOST_PAGE} 个相邻节点。</span>')
            if is_expanded and len(incident) > NEIGHBOR_PAGE:
                controls.append(
                    _link(
                        "收起相邻节点",
                        _graph_href(network_id, nodes=node_limit),
                        css="graph-collapse",
                    )
                )
            expand = "　".join(controls)
            cards.append(
                f'<article class="graph-node" id="{escape(anchor)}">\n'
                f"<h3>{escape(node['name'])}</h3>\n"
                f'<p class="graph-labels">{labels_html}</p>\n'
                f"{description}\n"
                f'<p class="graph-sources">出处：{_network_source_links(node["sources"], labels)}</p>\n'
                f"<h4>相邻节点与关系（{len(incident)}）</h4>\n"
                + (
                    '<p class="empty">没有相邻节点。</p>'
                    if not edge_rows
                    else '<ul class="graph-neighbors">\n' + "\n".join(edge_rows) + "\n</ul>"
                )
                + (f'\n<p class="graph-expand-row">{expand}</p>' if expand else "")
                + "\n</article>"
            )
        parts.append('<div class="graph-nodes">\n' + "\n".join(cards) + "\n</div>")
        if len(nodes) > node_limit:
            next_nodes = min(len(nodes), node_limit + NODE_PAGE, MOST_PAGE)
            if next_nodes > node_limit:
                more = _link(
                    f"显示更多节点（还剩 {len(nodes) - node_limit} 个）",
                    _graph_href(
                        network_id,
                        nodes=next_nodes,
                        node=expanded,
                        neighbors=neighbor_limit if expanded else None,
                    ),
                    css="graph-more-nodes",
                )
            else:
                more = f'<span class="graph-cap">最多显示前 {MOST_PAGE} 个节点。</span>'
            parts.append('<p class="graph-more">' + more + "</p>")
    parts.append("</section>")
    return document(f"知识网图谱：{network['name']}", "\n".join(parts))
