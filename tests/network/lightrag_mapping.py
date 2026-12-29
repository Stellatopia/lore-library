"""Offline mapping checks for LightRAG ``POST /query/data`` (issue #357 preparation).

Pure data helpers: no LightRAG import, no HTTP, no model, no file read. The offline probe builds
an import manifest from LoreLibrary's public read answers and checks a response-shaped test double
against it. A real run must replace the double with the actual captured response and must not treat
this module as proof of LightRAG behavior.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

SECTIONS = ("chunks", "references", "entities", "relationships")
READBACK_SECTIONS = ("chunks", "references")
CHUNK_SEPARATOR = "<SEP>"


def _normalize(text: str) -> str:
    return " ".join(text.split())


def build_manifest(documents: Iterable[Mapping | DocumentMap]) -> dict[tuple[str, str], dict]:
    """Map ``(library_id, file_path)`` to one document description.

    The key includes the library because the same raw path, Wiki path, filename or source id can
    exist in two libraries. A duplicate key is refused rather than silently replaced.
    """
    manifest: dict[tuple[str, str], dict] = {}
    for document in documents:
        entry = document.as_dict() if isinstance(document, DocumentMap) else dict(document)
        key = (entry["library_id"], entry["document_path"])
        if key in manifest:
            raise ValueError(f"duplicate document mapping for {key}")
        manifest[key] = entry
    return manifest


class DocumentMap:
    """One library document offered to LightRAG; ``document_path`` is the ``file_path`` sent."""

    def __init__(
        self,
        *,
        library_id: str,
        library_name: str,
        kind: str,
        document_path: str,
        filename: str | None = None,
        source_id: str | None = None,
        version: int | None = None,
        content_sha256: str | None = None,
        line_count: int | None = None,
    ):
        self.library_id = library_id
        self.library_name = library_name
        self.kind = kind
        self.document_path = document_path
        self.filename = filename
        self.source_id = source_id
        self.version = version
        self.content_sha256 = content_sha256
        self.line_count = line_count

    def as_dict(self) -> dict:
        return {
            "library_id": self.library_id,
            "library_name": self.library_name,
            "kind": self.kind,
            "document_path": self.document_path,
            "filename": self.filename,
            "source_id": self.source_id,
            "version": self.version,
            "content_sha256": self.content_sha256,
            "line_count": self.line_count,
        }


def map_file_path(
    file_path,
    manifest: Mapping[tuple[str, str], Mapping],
    *,
    library_id: str | None = None,
) -> dict:
    """Resolve one LightRAG ``file_path`` to a local document, or say why it cannot be checked.

    With ``library_id`` the lookup is exact to that library and workspace. Without it, a path held
    by more than one library is ``ambiguous_mapping``; the helper never guesses a library.
    """
    result = {"file_path": file_path, "library_id": library_id}
    if not isinstance(file_path, str) or not file_path.strip():
        return {
            **result,
            "status": "missing_mapping",
            "reason": "retrieval item has no non-empty file_path",
        }
    if library_id is not None:
        document = manifest.get((library_id, file_path))
        if document is not None:
            return _mapped(document)
        elsewhere = sorted(
            {
                found_library
                for (found_library, path) in manifest
                if path == file_path and found_library != library_id
            }
        )
        answer = {
            **result,
            "status": "unknown_mapping",
            "reason": "file_path is not in the import manifest for this library",
        }
        if elsewhere:
            answer["other_libraries_with_path"] = elsewhere
        return answer
    candidates = sorted(
        (document for (_, path), document in manifest.items() if path == file_path),
        key=lambda entry: entry["library_id"],
    )
    if not candidates:
        return {**result, "status": "unknown_mapping", "reason": "file_path is not in the import manifest"}
    if len(candidates) > 1:
        return {
            **result,
            "status": "ambiguous_mapping",
            "reason": "file_path exists in more than one library; library_id is required",
            "candidates": [
                {"library_id": entry["library_id"], "library_name": entry["library_name"]}
                for entry in candidates
            ],
        }
    return _mapped(candidates[0])


def _mapped(document: Mapping) -> dict:
    return {
        "status": "mapped",
        "file_path": document["document_path"],
        "library_id": document["library_id"],
        "library_name": document["library_name"],
        "kind": document["kind"],
        "document_path": document["document_path"],
        "filename": document.get("filename"),
        "source_id": document.get("source_id"),
        "version": document.get("version"),
        "content_sha256": document.get("content_sha256"),
        "line_count": document.get("line_count"),
    }


def _data_of(payload) -> Mapping:
    if not isinstance(payload, Mapping):
        raise ValueError("query/data payload is not an object")
    if "data" in payload:
        data = payload["data"]
        if not isinstance(data, Mapping):
            raise ValueError("query/data data field is not an object")
        return data
    return payload


def query_items(payload) -> tuple[list[dict], list[str]]:
    """Flatten the four retrieval lists into items with section and index, and name missing ones."""
    data = _data_of(payload)
    items: list[dict] = []
    missing: list[str] = []
    for section in SECTIONS:
        value = data.get(section)
        if value is None:
            missing.append(section)
            continue
        if not isinstance(value, list):
            raise ValueError(f"query/data section {section} is not a list")
        for index, item in enumerate(value):
            if not isinstance(item, Mapping):
                raise ValueError(f"query/data {section}[{index}] is not an object")
            items.append({"section": section, "index": index, **dict(item)})
    return items, missing


def _item_text(item: Mapping) -> str:
    for field in ("content", "description"):
        value = item.get(field)
        if isinstance(value, str):
            return value
    return ""


def _chunk_paths(payload) -> dict[str, str]:
    data = _data_of(payload)
    paths: dict[str, str] = {}
    chunks = data.get("chunks")
    if not isinstance(chunks, list):
        return paths
    for chunk in chunks:
        if not isinstance(chunk, Mapping):
            continue
        chunk_id = chunk.get("chunk_id")
        file_path = chunk.get("file_path")
        if isinstance(chunk_id, str) and isinstance(file_path, str) and file_path:
            paths[chunk_id] = file_path
    return paths


def _path_of_item(item: Mapping, chunk_paths: Mapping[str, str]) -> tuple[str | None, str | None]:
    direct = item.get("file_path")
    if isinstance(direct, str) and direct.strip():
        return direct, None
    if isinstance(direct, list) and direct and all(isinstance(part, str) for part in direct):
        unique = sorted(set(direct))
        if len(unique) == 1:
            return unique[0], None
        return None, "file_path lists more than one path"
    raw_ids = item.get("source_id")
    ids: list[str] = []
    if isinstance(raw_ids, str):
        ids = [part for part in raw_ids.split(CHUNK_SEPARATOR) if part]
    elif isinstance(raw_ids, list):
        for part in raw_ids:
            if isinstance(part, str):
                ids.extend(piece for piece in part.split(CHUNK_SEPARATOR) if piece)
    if not ids:
        if raw_ids is None and not direct:
            return None, "retrieval item has no file_path and no source_id"
        return None, "source_id does not name a chunk with a file_path in this response"
    missing = [name for name in ids if name not in chunk_paths]
    if missing:
        return None, f"source_id names chunks without file_path in this response: {missing}"
    paths = sorted({chunk_paths[name] for name in ids})
    if len(paths) != 1:
        return None, f"source_id names chunks in several documents: {paths}"
    return paths[0], f"derived from source_id through {len(ids)} chunk id(s)"


def check_query_data(
    payload,
    manifest: Mapping[tuple[str, str], Mapping],
    *,
    library_id: str | None = None,
    read_document: Callable[[Mapping], str] | None = None,
) -> dict:
    """Map every retrieval item and, when a reader is given, replay chunk/reference content.

    ``status`` is ``mapped`` only when there is at least one item and every item maps to a local
    document; missing or ambiguous mappings make it ``cannot_verify``. Readback mismatches are
    kept in ``readback`` and also make the overall status ``cannot_verify``.
    """
    items, missing_sections = query_items(payload)
    chunk_paths = _chunk_paths(payload)
    checked = []
    for item in items:
        file_path, note = _path_of_item(item, chunk_paths)
        mapping = map_file_path(file_path, manifest, library_id=library_id)
        if mapping["status"] == "missing_mapping" and note:
            mapping["reason"] = note
        elif mapping["status"] == "unknown_mapping" and note and note not in mapping["reason"]:
            mapping["detail"] = note
        identifiers = {
            name: item[name]
            for name in (
                "chunk_id",
                "reference_id",
                "source_id",
                "entity_name",
                "entity_type",
                "src_id",
                "tgt_id",
                "file_path",
            )
            if name in item and item[name] is not None
        }
        checked.append(
            {
                "section": item["section"],
                "index": item["index"],
                "identifiers": identifiers,
                "file_path": file_path if file_path is not None else item.get("file_path"),
                "mapping": mapping,
                "text": _item_text(item),
            }
        )
    unmapped = [item for item in checked if item["mapping"]["status"] != "mapped"]
    documents: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in checked:
        mapping = item["mapping"]
        if mapping["status"] != "mapped":
            continue
        key = (mapping["library_id"], mapping["document_path"])
        if key not in seen:
            seen.add(key)
            documents.append(
                {
                    "library_id": mapping["library_id"],
                    "library_name": mapping["library_name"],
                    "kind": mapping["kind"],
                    "document_path": mapping["document_path"],
                    "filename": mapping["filename"],
                    "source_id": mapping["source_id"],
                    "version": mapping["version"],
                    "content_sha256": mapping["content_sha256"],
                    "line_count": mapping["line_count"],
                }
            )
    readback = verify_readback(checked, read_document) if read_document is not None else None
    if not checked:
        status = "no_results"
    elif unmapped:
        status = "cannot_verify"
    elif readback is not None and readback["status"] == "cannot_verify":
        status = "cannot_verify"
    else:
        status = "mapped"
    return {
        "status": status,
        "library_id": library_id,
        "items": checked,
        "mapped_documents": documents,
        "unmapped_count": len(unmapped),
        "missing_sections": missing_sections,
        "readback": readback,
    }


def verify_readback(items: list[Mapping], read_document: Callable[[Mapping], str]) -> dict:
    """Compare each chunk/reference content with the mapped local document through ``read_document``."""
    entries = []
    cache: dict[tuple[str, str], str] = {}
    for item in items:
        if item["section"] not in READBACK_SECTIONS:
            continue
        text = item.get("text")
        mapping = item["mapping"]
        entry = {
            "section": item["section"],
            "index": item["index"],
            "chunk_id": item["identifiers"].get("chunk_id"),
            "reference_id": item["identifiers"].get("reference_id"),
        }
        if mapping["status"] != "mapped":
            entries.append({**entry, "status": "cannot_verify", "reason": mapping["status"]})
            continue
        if not isinstance(text, str) or not text:
            entries.append({**entry, "status": "cannot_verify", "reason": "item has no content"})
            continue
        key = (mapping["library_id"], mapping["document_path"])
        try:
            if key not in cache:
                actual = read_document(mapping)
                if not isinstance(actual, str):
                    raise TypeError("read_document did not return text")
                cache[key] = actual
        except Exception as error:  # the reader failure is reported, not hidden or guessed
            entries.append(
                {**entry, "status": "cannot_verify", "reason": f"readback failed: {type(error).__name__}"}
            )
            continue
        actual = cache[key]
        exact = text in actual
        normalized = _normalize(text) in _normalize(actual)
        if exact:
            status = "verified"
        elif normalized:
            status = "normalized_only"
        else:
            status = "content_mismatch"
        entries.append(
            {
                **entry,
                "status": status,
                "exact": exact,
                "normalized": normalized,
                "library_id": mapping["library_id"],
                "document_path": mapping["document_path"],
                "source_id": mapping["source_id"],
            }
        )
    if not entries:
        status = "no_content"
    elif all(entry["status"] == "verified" for entry in entries):
        status = "verified"
    else:
        status = "cannot_verify"
    return {"status": status, "items": entries}


def unique_word_status(report: Mapping, expected: Mapping[str, Mapping]) -> dict:
    """Check where each unique word appears among the mapped retrieval items.

    ``expected`` maps a word to ``{"library_id": ..., "document_path": ...}``. A word is
    ``only_correct`` only when every item whose text holds it maps to that library and document;
    an unmapped item that holds it is ``cannot_verify``; any item mapping elsewhere is
    ``wrong_source``; absent from all items is ``not_returned``.
    """
    result = {}
    for word, owner in expected.items():
        hits = []
        for item in report["items"]:
            if word not in (item.get("text") or ""):
                continue
            mapping = item["mapping"]
            entry = {
                "section": item["section"],
                "index": item["index"],
                "identifiers": item["identifiers"],
                "mapping_status": mapping["status"],
                "library_id": mapping.get("library_id"),
                "document_path": mapping.get("document_path"),
                "source_id": mapping.get("source_id"),
            }
            if mapping["status"] != "mapped":
                entry["status"] = "cannot_verify"
            elif (
                mapping["library_id"] == owner["library_id"]
                and mapping["document_path"] == owner["document_path"]
            ):
                entry["status"] = "correct"
            else:
                entry["status"] = "wrong_source"
            hits.append(entry)
        if not hits:
            status = "not_returned"
        elif any(hit["status"] == "wrong_source" for hit in hits):
            status = "wrong_source"
        elif any(hit["status"] == "cannot_verify" for hit in hits):
            status = "cannot_verify"
        else:
            status = "only_correct"
        result[word] = {"status": status, "hits": hits}
    return result
