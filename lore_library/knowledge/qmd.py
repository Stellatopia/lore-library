"""QMD adapter: the library's AI Wiki as one isolated BM25 collection.

QMD owns tokenisation, indexing and scoring; this module only invokes its CLI and maps its JSON
output. The authoritative wiki lives in PostgreSQL; each refresh rewrites the collection's file
directory from the stored articles, so the index can be dropped and rebuilt at any time. The QMD
config and index live under the runtime directory (XDG overrides) and nowhere else.
"""

import hashlib
import json
import os
import re
import subprocess
import time

HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? @@")


def collection(library_id):
    return f"lib-{library_id}"


def _environment(settings):
    """QMD gets the service's PATH and locale, and only its own directories; no other value."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")}
    for name in ("config", "cache", "data"):
        (settings.qmd_home / name).mkdir(parents=True, exist_ok=True)
    env.update(
        XDG_CONFIG_HOME=str(settings.qmd_home / "config"),
        XDG_CACHE_HOME=str(settings.qmd_home / "cache"),
        XDG_DATA_HOME=str(settings.qmd_home / "data"),
        QMD_FORCE_CPU="1",
    )
    return env


def _qmd(settings, *args):
    proc = subprocess.run(
        [str(settings.qmd_bin), *args],
        env=_environment(settings),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"qmd {args[0]} failed: {proc.stderr.strip()[-400:]}")
    return proc.stdout


def _collections(settings):
    return _qmd(settings, "collection", "list")


def _materialize(settings, library_id, articles):
    """Write stored articles to the collection directory; return {filename: sha256}."""
    directory = settings.library_wiki_dir(library_id)
    directory.mkdir(parents=True, exist_ok=True)
    wanted = {a["filename"] for a in articles}
    for path in directory.glob("*.md"):
        if path.name not in wanted:
            path.unlink()
    manifest = {}
    for article in articles:
        data = article["content"].encode("utf-8")
        path = directory / article["filename"]
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
        manifest[article["filename"]] = hashlib.sha256(data).hexdigest()
    return manifest


def _manifest_path(settings, library_id):
    return settings.library_wiki_dir(library_id).parent / "manifest.json"


def _invalidate(settings, library_id):
    """Withdraw the current marker before any index side effect: a failed rebuild is never current."""
    _manifest_path(settings, library_id).unlink(missing_ok=True)


def _publish_manifest(settings, library_id, manifest):
    """Make the marker current atomically, after the index content is durable."""
    path = _manifest_path(settings, library_id)
    temporary = path.with_name("manifest.json.part")
    temporary.write_text(json.dumps(manifest), encoding="utf-8")
    os.replace(temporary, path)


def status(settings, library_id, articles):
    """Index status; `current` means the index was built from exactly these articles."""
    name = collection(library_id)
    exists = re.search(rf"^{name} \(qmd://", _collections(settings), re.M) is not None
    base = {"engine": "qmd", "mode": "bm25", "collection": name, "wiki_articles": len(articles)}
    if not exists:
        return {**base, "files_indexed": 0, "current": False}
    listing = _qmd(settings, "ls", name)
    files = [line.split()[-1] for line in listing.splitlines() if line.strip()]
    manifest_path = _manifest_path(settings, library_id)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = None  # absent, or withdrawn and half-replaced by a crash: not current
    now = {a["filename"]: hashlib.sha256(a["content"].encode("utf-8")).hexdigest() for a in articles}
    return {**base, "files_indexed": len(files), "current": manifest == now and len(files) == len(articles)}


def build(settings, library_id, articles):
    """Rebuild from exactly these articles. The marker is current only after a successful update."""
    started = time.time()
    name = collection(library_id)
    _invalidate(settings, library_id)
    manifest = _materialize(settings, library_id, articles)
    if re.search(rf"^{name} \(qmd://", _collections(settings), re.M) is None:
        _qmd(settings, "collection", "add", str(settings.library_wiki_dir(library_id)), "--name", name)
    _qmd(settings, "update")
    # The withdrawn marker makes `status` not current; compare the indexed files with the snapshot.
    if status(settings, library_id, articles)["files_indexed"] == len(articles):
        _publish_manifest(settings, library_id, manifest)
    return {**status(settings, library_id, articles), "duration_s": round(time.time() - started, 2)}


def search(settings, library_id, query, top_k):
    """Raw QMD BM25 results: rank order and scores are QMD's, unchanged."""
    raw = _qmd(settings, "search", query, "-c", collection(library_id), "-n", str(top_k), "--format", "json")
    results = json.loads(raw) if raw.strip() else []
    hits = []
    for rank, result in enumerate(results, start=1):
        hunk = HUNK.search(result.get("snippet") or "")
        start = int(hunk.group(1)) if hunk else int(result["line"])
        count = int(hunk.group(2)) if hunk and hunk.group(2) is not None else 1
        filename = result["file"].split(f"//{collection(library_id)}/", 1)[-1]
        hits.append(
            {
                "rank": rank,
                "score": result["score"],
                "filename": filename,
                "start_line": start,
                "end_line": start + max(count, 1) - 1,
                "snippet": result.get("snippet") or "",
            }
        )
    return hits
