"""Fixed, whole-compile Wiki changes. Only the current batch can be pending.

The private runtime directory is outside the library and QMD collections. Unlike run
traces these files are not pruned. As with apply(), the hub owns one open DiskLibrary
per library. Callers checking a version before a write must hold library.locked()
through that write. Pending here means unpublished and not rejected. Only NetworkService checks votes
against current memberships.
"""

import json
import os
import posixpath
from collections.abc import Mapping
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from lore_library import frontmatter, source_store
from lore_library.citations import parse_article, verify_article
from lore_library.files_relations import check_relations, relations_of
from lore_library.library_disk import (
    ARTICLE_CATEGORIES,
    INDEX,
    WIKI,
    DiskLibrary,
    LibraryError,
    _chain,
    _load,
    _write,
)

CURRENT = "current.json"


def active_source(record, day):
    """Compile and release use the same inclusive validity days."""
    fields = record["frontmatter"]
    start, end = fields.get("lore_valid_from"), fields.get("lore_valid_until")
    return record["status"] in ("current", "") and (not start or start <= day) and (not end or day <= end)


def _content(text):
    """Compile dates and YAML formatting alone do not make a new proposal."""
    head, body = frontmatter.split(text)
    fields = frontmatter.load(head)
    fields.pop("created", None)
    fields.pop("updated", None)
    return fields, body


def _checked_bytes(library, path, baseline):
    try:
        data = library.read_bytes(path)
    except LibraryError as error:
        if error.reason == "invalid-source-file" and path not in baseline:
            return None
        raise
    if sha256(data).hexdigest() != baseline.get(path):
        raise ValueError(f"changed during compile: {path}")
    return data


def _manifest(library, changes, baseline):
    items, cited = [], set()
    for path, data in sorted(changes.items()):
        parts = path.split("/")
        if (
            len(parts) != 3
            or parts[0] != WIKI
            or parts[1] not in ARTICLE_CATEGORIES
            or parts[2] == INDEX
            or not parts[2].endswith(".md")
            or "\\" in path
        ):
            raise ValueError(f"not a Wiki article: {path}")
        old = _checked_bytes(library, path, baseline)
        before = old.decode() if old is not None else None
        text = data.decode() if data is not None else None
        if text == before or (text is not None and before is not None and _content(text) == _content(before)):
            continue
        action = "remove" if text is None else "create" if before is None else "update"
        items.append(dict(path=path, action=action, base_sha256=baseline.get(path), before=before, text=text))
        if text is None:
            continue
        article = parse_article(text, posixpath.dirname(path))
        cited.update(citation.path for citation in article.citations)
    return items, _source_snapshot(library, cited, baseline)


def _source_snapshot(library, cited, baseline):
    sources = {}
    versions = library.source_versions() if cited else {}
    for path in sorted(cited):
        source = _checked_bytes(library, path, baseline)
        if source is None:
            raise ValueError(f"missing source: {path}")
        record = library.record_from_bytes(path, source)
        sources[path] = dict(
            source_id=record["source_id"],
            version=versions.get(path) or library.revision(),
            content_sha256=record["content_sha256"],
            file_sha256=baseline[path],
        )
    return sources


def _checksum(batch):
    """Detect a damaged but still parseable file before using the saved change ID."""
    return sha256(json.dumps(batch, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _save(directory, name, batch):
    data = {**batch, "checksum": _checksum(batch)}
    _write(directory, name, json.dumps(data, ensure_ascii=False).encode())


def _same_changes(batch, items, sources):
    def key(item):
        text = item["text"]
        return item["path"], item["base_sha256"], _content(text) if text is not None else None

    return batch["sources"] == sources and list(map(key, batch["items"])) == list(map(key, items))


class WikiCandidates:
    def __init__(self, runtime_dir: Path, library: DiskLibrary):
        if runtime_dir.resolve().is_relative_to(library.path.resolve()):
            raise ValueError("Wiki candidate storage must be outside the library")
        self.runtime_dir = runtime_dir
        self.library = library
        self.key = sha256(library.wiki_id.encode()).hexdigest()

    @contextmanager
    def _directory(self, *, create=True):
        with self.library.locked():
            if create:
                self.runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            root = os.open(self.runtime_dir, source_store.DIR_FLAGS)
            directory = _chain(root, "wiki-candidates", self.key, create=create)
            try:
                yield directory
            finally:
                os.close(directory)

    def _read(self, directory, name=CURRENT):
        data = _load(directory, name)
        if data is None:
            return None
        batch = json.loads(data)
        if batch.pop("checksum", None) != _checksum(batch):
            raise ValueError("damaged Wiki candidate")
        if batch["library_id"] != self.library.wiki_id:
            raise ValueError("wrong library for Wiki candidate")
        return batch

    def register(self, changes: Mapping[str, bytes | None], baseline: Mapping[str, str]):
        """Register validated article files and drops together, before backlink/index generation.

        Use the survey's file digests. A retry returns the original snapshot, even if rejected.
        A new version always gets a fresh ID, including when content reverts to an older version.
        """
        with self._directory() as directory:
            items, sources = _manifest(self.library, changes, baseline)
            current = self._read(directory)
            if current and _same_changes(current, items, sources):
                # An already published batch is the library as it stands: nothing is proposed again.
                return None if current.get("published") else (current if items else None)
            if not items and (not current or current["reason"]):
                return None
            last = current["last_rejection"] if current else None
            if current and current["reason"]:
                last = {"change_id": current["change_id"], "reason": current["reason"]}
                _save(directory, f"{UUID(current['change_id'])}.json", current)
            if current and current.get("published"):
                # The current record is about to be replaced: the released snapshot goes under
                # its own ID first. A failed copy raises before CURRENT is touched, so the
                # register can be retried with the original record standing.
                _save(directory, f"{UUID(current['change_id'])}.json", current)
            batch = dict(
                library_id=self.library.wiki_id,
                change_id=str(uuid4()) if items else None,
                items=items,
                sources=sources,
                reason=None,
                last_rejection=last,
            )
            _save(directory, CURRENT, batch)
            return batch if items else None

    def latest(self):
        """Current management batch, including a refusal. Listing an empty library creates no store."""
        with self.library.locked():
            try:
                root = os.open(self.runtime_dir, source_store.DIR_FLAGS)
            except FileNotFoundError:
                return None
            try:
                batch = self._read(root, f"wiki-candidates/{self.key}/{CURRENT}")
                return batch if batch and batch["change_id"] else None
            finally:
                os.close(root)

    def pending(self, change_id=None):
        """Management lookup only. A stale, rejected or already published version never resolves."""
        with self._directory() as directory:
            batch = self._read(directory)
            if not batch or not batch["change_id"] or batch["reason"] or batch.get("published"):
                return None
            return batch if change_id is None or batch["change_id"] == change_id else None

    def preview(self, change_id: str):
        """Read the current proposal or a retained refusal, never as a publication grant."""
        with self._directory() as directory:
            current = self._read(directory)
            if current and current["change_id"] == change_id:
                return current
            return self._read(directory, f"{UUID(change_id)}.json")

    def current(self, change_id: str):
        """An exact version match, including a refusal but never a historical snapshot."""
        try:
            with self._directory(create=False) as directory:
                batch = self._read(directory)
        except FileNotFoundError:
            return None
        except LibraryError as error:
            if error.reason == "path-missing":
                return None
            raise
        return batch if change_id and batch and batch["change_id"] == change_id else None

    def verify_evidence(self, batch):
        """Recheck the complete reviewed delta while the caller holds the library lock."""
        items = batch["items"]
        base = {i["path"]: i["base_sha256"] for i in items if i["base_sha256"] is not None}
        cited = set()
        for item in items:
            path = item["path"]
            _checked_bytes(self.library, path, base)
            if item["action"] == "remove":
                continue
            article = parse_article(item["text"], posixpath.dirname(path))
            if not verify_article(article, self.library.raw_source).ok:
                raise ValueError(f"invalid Wiki citations: {path}")
            keys = {citation.key for citation in article.citations}
            _, errors, _ = check_relations(relations_of(article.frontmatter), keys, set())
            if errors:
                raise ValueError(f"invalid Wiki relation: {path}")
            cited.update(citation.path for citation in article.citations)

        sources = batch["sources"]
        files = {path: source["file_sha256"] for path, source in sources.items()}
        if _source_snapshot(self.library, cited, files) != sources:
            raise ValueError("changed Wiki evidence")
        # source_versions can still identify the first addition after a byte-identical re-upload.
        for path in cited:
            additions = self.library.git.run(
                "log", "-2", "--diff-filter=A", "--format=%H", "--", path
            ).split()
            if (
                len(additions) > 1
                and self.library.history()[-sources[path]["version"]]["commit"] != additions[0]
            ):
                raise ValueError(f"replaced Wiki source: {path}")

    def record_approval(self, change_id: str, network_id: str, selected_at: str):
        """Persist a single membership's decision alongside the version it judged."""
        with self._directory() as directory:
            batch = self._read(directory)
            if not change_id or not batch or batch["change_id"] != change_id or batch["reason"]:
                raise ValueError("stale or rejected Wiki candidate")
            approvals = {**batch.get("approvals", {}), network_id: selected_at}
            updated = {**batch, "approvals": approvals}
            try:
                _save(directory, CURRENT, updated)
            except OSError:
                # A failed directory sync can leave the new vote visible after replace.
                # Confirm that exact write under the lock before returning the one ready result.
                if self._read(directory) != updated:
                    raise
                try:
                    os.fsync(directory)
                except OSError:
                    # Restore the previous votes so a retry can still complete this batch.
                    _save(directory, CURRENT, batch)
                    raise

    def record_publication(self, change_id: str, commit: str, revision: int):
        """Keep the released result with the approvals it carried, beside the version it judged.

        The batch stops being pending but stays resolvable by its exact change ID, so a retry of
        the publication or a later audit finds the commit the votes name. Both copies are kept:
        the current record and the snapshot under the change ID. A call on an already published
        batch rewrites only a lost history copy and touches nothing else.
        """
        with self._directory() as directory:
            batch = self._read(directory)
            if not batch or batch["change_id"] != change_id:
                raise ValueError("stale Wiki candidate")
            if not batch.get("published"):
                batch["published"] = dict(commit=commit, revision=revision)
                _save(directory, CURRENT, batch)
            _save(directory, f"{UUID(change_id)}.json", batch)
            return batch

    def record_rejection(self, change_id: str, reason: str, *, network_id: str | None = None):
        """Persist the terminal result supplied by the approval owner. Do not tally votes."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("a rejection reason is required")
        with self._directory() as directory:
            batch = self._read(directory)
            if not change_id or not batch or batch["change_id"] != change_id:
                raise ValueError("stale Wiki candidate")
            if batch["reason"] is not None:
                if batch["reason"] != reason:
                    raise ValueError("Wiki candidate already rejected")
                return batch
            batch["reason"] = reason
            if network_id is not None:
                batch["rejected_by"] = network_id
            _save(directory, CURRENT, batch)
            return batch
