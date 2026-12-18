"""QMD adapter: the library's AI Wiki as one isolated BM25 collection.

QMD owns tokenisation, indexing and scoring; this module only invokes its CLI and maps its JSON
output. The authoritative wiki lives in PostgreSQL; each refresh rewrites the collection's file
directory from the stored articles, so the index can be dropped and rebuilt at any time. The QMD
config and index live under the runtime directory (XDG overrides) and nowhere else.

The index is current only when QMD lists exactly the stored articles, the files it read carry the
committed bytes and the published marker says so: a count alone cannot tell a swapped filename
or an edited file.
"""

import hashlib
import json
import math
import os
import re
import subprocess
import time

from lore_library.lifecycle import verify_qmd_index_inventory

HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? @@")


class QmdError(RuntimeError):
    """Sanitized QMD adapter failure (missing/failing process, timeout, or malformed output)."""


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


def _reject_json_constant(token):
    raise ValueError(f"non-standard JSON constant: {token}")


def _parse_finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite float: {token}")
    return value


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _qmd(settings, *args):
    try:
        proc = subprocess.run(
            [str(settings.qmd_bin), *args],
            env=_environment(settings),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise QmdError(f"qmd {args[0]} unavailable") from exc
    except UnicodeDecodeError as exc:
        raise QmdError(f"qmd {args[0]} returned malformed output") from exc
    if proc.returncode != 0:
        raise QmdError(f"qmd {args[0]} failed")
    return proc.stdout


def _collections(settings):
    return _qmd(settings, "collection", "list")


def _exists(settings, name):
    return re.search(rf"^{name} \(qmd://", _collections(settings), re.M) is not None


def _indexed_uris(settings, name):
    """The qmd:// URIs QMD lists for the collection (an empty collection prints a notice instead)."""
    uris = []
    for line in _qmd(settings, "ls", name).splitlines():
        tokens = line.split()
        if tokens and tokens[-1].startswith("qmd://"):
            uris.append(tokens[-1])
    return uris


def _materialized_digests(settings, library_id):
    """Digests of the Markdown files actually present in the collection directory."""
    directory = settings.library_wiki_dir(library_id)
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(directory.glob("*.md"))
    }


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


def _stored_manifest(settings, library_id):
    manifest_path = _manifest_path(settings, library_id)
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # absent, or withdrawn and half-replaced by a crash: not current


def status(settings, library_id, articles):
    """Index status; `current` means the index holds exactly these committed articles."""
    name = collection(library_id)
    base = {"engine": "qmd", "mode": "bm25", "collection": name, "wiki_articles": len(articles)}
    if not _exists(settings, name):
        return {**base, "files_indexed": 0, "current": False}
    indexed = _indexed_uris(settings, name)
    current = verify_qmd_index_inventory(
        collection_name=name,
        articles=articles,
        indexed_uris=indexed,
        materialized_digests=_materialized_digests(settings, library_id),
        stored_manifest=_stored_manifest(settings, library_id),
    )
    return {**base, "files_indexed": len(indexed), "current": current}


def build(settings, library_id, articles):
    """Rebuild from exactly these articles. The marker is published only after a successful update;
    `status` then holds the index to it, so a drift the update did not repair stays not current."""
    started = time.time()
    name = collection(library_id)
    _invalidate(settings, library_id)
    manifest = _materialize(settings, library_id, articles)
    if not _exists(settings, name):
        _qmd(settings, "collection", "add", str(settings.library_wiki_dir(library_id)), "--name", name)
    _qmd(settings, "update")
    if articles and status(settings, library_id, articles)["files_indexed"] == len(articles):
        _publish_manifest(settings, library_id, manifest)
    return {**status(settings, library_id, articles), "duration_s": round(time.time() - started, 2)}


def search(settings, library_id, query, top_k):
    """Raw QMD BM25 results: rank order and scores are QMD's, unchanged."""
    name = collection(library_id)
    raw = _qmd(settings, "search", "-c", name, "-n", str(top_k), "--format", "json", "--", query)
    try:
        results = (
            json.loads(raw, parse_constant=_reject_json_constant, parse_float=_parse_finite_float)
            if raw.strip()
            else []
        )
    except ValueError as exc:
        raise QmdError("qmd search returned malformed JSON") from exc
    if not isinstance(results, list):
        raise QmdError("qmd search returned unexpected output")
    hits = []
    for rank, result in enumerate(results, start=1):
        if not isinstance(result, dict):
            raise QmdError("qmd search returned malformed hit")
        file_uri = result.get("file")
        score = result.get("score")
        snippet = result.get("snippet")
        if snippet is None:
            snippet = ""
        if not isinstance(file_uri, str) or not _is_finite_number(score) or not isinstance(snippet, str):
            raise QmdError("qmd search returned malformed hit")
        hunk = HUNK.search(snippet)
        if hunk:
            start = int(hunk.group(1))
            count = int(hunk.group(2)) if hunk.group(2) is not None else 1
        else:
            line = result.get("line")
            if not isinstance(line, int) or isinstance(line, bool):
                raise QmdError("qmd search returned malformed hit")
            start = line
            count = 1
        filename = file_uri.split(f"//{name}/", 1)[-1]
        hits.append(
            {
                "rank": rank,
                "score": score,
                "filename": filename,
                "start_line": start,
                "end_line": start + max(count, 1) - 1,
                "snippet": snippet,
            }
        )
    return hits
