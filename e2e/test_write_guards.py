"""Live page writes. Only the browser submits forms. HTTP and Git are read-only witnesses."""

import hashlib
import os
import uuid
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin

import pytest
from reportlab.pdfgen.canvas import Canvas

from e2e.support import SOURCE_FILE, library_id_from_url, query_of
from lore_library.config import configured_upload_bytes
from lore_library.library_git import LibraryGit

pytestmark = pytest.mark.e2e


def _create(page, target):
    assert os.environ.get("LORE_LIBRARY_ROOT"), "请设置与隔离服务相同的 LORE_LIBRARY_ROOT"
    root = Path(os.environ["LORE_LIBRARY_ROOT"])
    assert root.is_absolute() and root.resolve(strict=True) == root
    name = f"guards-{uuid.uuid4().hex[:12]}"
    page.goto(target.base_url)
    page.get_by_label("名字").fill(name)
    page.get_by_label("标题").fill(name)
    page.get_by_role("button", name="新建库", exact=True).click()
    library_id = library_id_from_url(page.url)
    api = f"/v1/libraries/{library_id}"
    assert target.verifier.get_json(api)["name"] == name
    git = LibraryGit(root / "topics" / name)
    git.assert_toplevel()
    assert library_id in (git.directory / "config.md").read_text(encoding="utf-8")
    return api, git, name


def _back_to_library(page, name):
    page.get_by_role("link", name="LoreLibrary", exact=True).click()
    page.get_by_role("link", name=name, exact=True).click()


def _submit(page, button, expected, *, timeout=30000):
    submit = page.get_by_role("button", name=button, exact=True)
    form = submit.locator("xpath=ancestor::form")
    action = form.get_attribute("action")
    assert action and form.get_attribute("method").lower() == "post"
    url = urljoin(page.url, action)
    assert url.startswith(urljoin(page.url, "/"))
    if button == "确认删除":
        assert url == page.url
    with page.expect_response(lambda r: r.url == url and r.request.method == "POST", timeout=timeout) as sent:
        submit.click(timeout=timeout)
    assert sent.value.status == expected, (button, sent.value.status)


def _upload(page, verifier, api, name, data, *, reject=False):
    page.locator('input[type="file"]').set_input_files(
        {
            "name": name,
            "mimeType": "application/pdf" if name.endswith(".pdf") else "text/markdown",
            "buffer": data,
        }
    )
    _submit(page, "上传", 413 if reject else 303)
    if reject:
        assert "source-too-large" in page.locator(".error-kind").inner_text()
        return None
    digest = hashlib.sha256(data).hexdigest()
    item = verifier.get_json(f"{api}/sources/{digest}")
    assert item["id"] == digest and item["filename"] == name
    assert query_of(page.url)["path"] == [item["path"]]
    assert verifier.get(f"{api}/sources/{digest}/content").content == data
    return item


def _snapshot(verifier, api, git):
    assert not git.run("--no-optional-locks", "status", "--porcelain", "--untracked-files=all")
    attachments = sorted(
        path.relative_to(git.directory)
        for area in ("lore/originals", "lore/sources")
        for path in (git.directory / area).rglob("*")
        if path.is_file()
    )
    return {
        "head": git.head(),
        "revision": verifier.get_json(api)["revision"],
        "sources": verifier.get_json(f"{api}/sources")["items"],
        "wiki": verifier.get_json(f"{api}/wiki")["items"],
        "attachments": attachments,
    }


def test_cancel_refuse_then_remove_a_cited_source(target, session):
    page, read = session.page, target.verifier
    api, git, name = _create(page, target)
    source = _upload(page, read, api, SOURCE_FILE.name, SOURCE_FILE.read_bytes())
    _back_to_library(page, name)
    # Compile before the second upload so deletion must remove the whole article.
    _submit(page, "编译", 200, timeout=target.compile_timeout_s * 1000)
    assert page.locator(".compile-status").inner_text() == "状态：completed"
    articles = {a["path"] for a in read.get_json(f"{api}/wiki")["items"] if a["sources"] == [source["path"]]}
    assert articles
    for path in articles:
        article = read.get_json(f"{api}/wiki/{Path(path).name}")
        assert any(check["path"] == source["path"] and check["ok"] for check in article["checks"])
    page.get_by_role("link", name="回到库", exact=True).click()
    kept = _upload(page, read, api, "keep.md", b"Independent stock record: 92 packs.\n")
    before = _snapshot(read, api, git)
    assert {row["id"] for row in before["sources"]} == {source["id"], kept["id"]}

    def open_confirmation():
        _back_to_library(page, name)
        page.get_by_role("link", name="来源列表", exact=True).click()
        row = page.locator("tr.source-row").filter(has_text=SOURCE_FILE.name)
        row.locator(".source-title a").click()
        assert query_of(page.url)["path"] == [source["path"]]
        page.get_by_role("link", name="删除这份来源", exact=True).click()
        assert SOURCE_FILE.name in page.locator(".remove-source-name").inner_text()
        assert articles <= set(page.locator(".remove-affected a").all_text_contents())

    open_confirmation()
    page.get_by_role("link", name="不删，回去", exact=True).click()
    assert query_of(page.url)["path"] == [source["path"]]
    assert _snapshot(read, api, git) == before

    open_confirmation()
    page.get_by_role("checkbox", name="我知道这一步撤不回").check()
    reason = page.locator(".remove-confirm input[name=reason]")
    page.get_by_role("button", name="确认删除", exact=True).click()
    assert reason.evaluate("input => input.validity.valueMissing")
    assert _snapshot(read, api, git) == before
    reason.fill("   ")
    _submit(page, "确认删除", 422)
    assert "invalid-input" in page.locator(".error-kind").inner_text()
    assert _snapshot(read, api, git) == before

    open_confirmation()
    page.get_by_role("checkbox", name="我知道这一步撤不回").check()
    reason.fill("重复的合成记录")
    _submit(page, "确认删除", 200)
    assert page.get_by_role("heading", name="已删除", exact=True).is_visible()
    assert set(page.locator(".deleted-articles li").all_text_contents()) == articles
    read.get(f"{api}/sources/{source['id']}", expected=404)
    assert read.get_json(f"{api}/sources/{kept['id']}")["id"] == kept["id"]
    after = _snapshot(read, api, git)
    assert after["revision"] == before["revision"] + 1
    assert git.run("rev-parse", "HEAD^").strip() == before["head"]
    assert [row["id"] for row in after["sources"]] == [kept["id"]]
    assert not articles.intersection(row["path"] for row in after["wiki"])
    assert "重复的合成记录" in git.run("log", "-1", "--format=%s")
    for path in [source["path"], *articles]:
        history = read.get_json(f"{api}/history", params={"path": path})
        assert not history["exists"]
        assert history["commits"][0]["commit"] == after["head"]
        assert history["commits"][0]["operation"] == "remove-source"


def test_pdf_limit_accepts_exact_bytes_and_refuses_one_more(target, session):
    limit = configured_upload_bytes()
    page, read = session.page, target.verifier
    api, git, name = _create(page, target)
    buffer = BytesIO()
    document = Canvas(buffer)
    document.drawString(72, 720, "Synthetic ledger 286: 92 packs")
    document.save()
    # Whitespace inside the trailer dictionary changes neither xref offsets nor the EOF marker.
    prefix, marker, tail = buffer.getvalue().rpartition(b"trailer\n<<")
    assert marker and tail.endswith(b"%%EOF\n")
    padded = (prefix + marker).ljust(limit - len(tail), b" ")
    data = padded + tail
    assert len(data) == limit
    original = git.head()
    item = _upload(page, read, api, "exact.pdf", data)
    assert item["format"] == "pdf" and item["page_count"] == 1
    assert git.run("rev-parse", "HEAD^").strip() == original
    before = _snapshot(read, api, git)
    assert [row["id"] for row in before["sources"]] == [item["id"]]
    assert Path("lore/originals", item["id"] + ".pdf") in before["attachments"]
    assert Path("lore/sources/papers", Path(item["path"]).stem + ".json") in before["attachments"]

    _back_to_library(page, name)
    _upload(page, read, api, "over.pdf", padded + b" " + tail, reject=True)
    assert _snapshot(read, api, git) == before
