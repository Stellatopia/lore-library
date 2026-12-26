"""LightRAG public HTTP API client for the knowledge network index (issue #150).

Only the standard library is used. The client calls the document ingestion endpoints
(``POST /documents/text``, ``GET /documents/track_status/{track_id}``,
``DELETE /documents/delete_document``) and ``POST /query/data`` as LightRAG v1.5.8 serves them.
The optional API key is read from the environment or from a key command and only goes into the
``X-API-Key`` request header; it is never logged, recorded or stored.

``LightRAGClient.from_env`` reads:
  LORE_LIBRARY_LIGHTRAG_URL             base URL, e.g. ``http://127.0.0.1:9621``
  LORE_LIBRARY_LIGHTRAG_KEY_COMMAND     command that prints the key (preferred when set)
  LORE_LIBRARY_LIGHTRAG_KEY             literal key
  LORE_LIBRARY_LIGHTRAG_TIMEOUT_S       per-request timeout in seconds (default 30)
  LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S  maximum wait for processing or deletion (default 300)
"""

import hashlib
import json
import math
import os
import re
import shlex
import time
import urllib.error
import urllib.parse
import urllib.request

from lore_library.knowledge.credential import read_key
from lore_library.knowledge.llm import ModelError

DEFAULT_TIMEOUT = 30.0
DEFAULT_POLL_TIMEOUT = 300.0
DEFAULT_POLL_INTERVAL = 0.2
QUERY_MODES = ("local", "global", "hybrid", "naive", "mix", "bypass")
TERMINAL_FAILED = "failed"
TERMINAL_PROCESSED = "processed"
DOCUMENT_STATUSES = frozenset(
    {
        "pending",
        "parsing",
        "analyzing",
        "processing",
        "preprocessed",
        "processed",
        "failed",
        "deleting",
    }
)


class LightRAGError(Exception):
    """A LightRAG request that was refused, failed, timed out or answered an unusable shape."""

    def __init__(self, message, *, status=None):
        self.status = status
        super().__init__(message)


class TextInsertRejected(LightRAGError):
    """The named text POST was refused before LightRAG handed it to its worker."""


def _before_text_enqueue(status, body):
    # v1.5.8 authenticates and validates the input/chunking before scheduling.
    if status in (401, 422):
        return True
    if len(body) > 600:
        return False
    try:
        response = json.loads(body)
    except ValueError:
        return False
    detail = response.get("detail") if isinstance(response, dict) else None
    if not isinstance(detail, str):
        return False
    if status == 400:
        return detail == "A valid file_source is required for text insertion"
    if status == 403:
        return detail in (
            "Invalid API Key",
            "API Key required",
            "API Key required or login authentication required.",
            "API Key required. Send it as 'Authorization: Bearer <key>' or as the X-API-Key header.",
        )
    if status == 409:
        return detail in (
            "Document scan is classifying files. Wait for the classification phase "
            "to finish before submitting new work.",
            "Pipeline is clearing or deleting documents. Wait for the running job "
            "to finish before submitting new work.",
            "A retry of failed documents is draining the pipeline. Wait for it to finish "
            "before submitting new work.",
        )
    if status == 413:
        return (
            re.fullmatch(r"Request body too large\. This endpoint accepts at most [0-9]+ bytes\.", detail)
            is not None
        )
    if status == 429:
        # /documents/text reserves exactly one document. A generic rate limit says
        # nothing about whether the service has already accepted this named input.
        cap = re.fullmatch(
            r"Pipeline is at capacity: ([0-9]+) document\(s\) already active or reserved, "
            r"1 requested, capacity ([1-9][0-9]*)\. Retry once documents finish processing\.",
            detail,
        )
        return cap is not None and int(cap[1]) >= int(cap[2])
    if status == 503:
        return detail == (
            "Cannot determine how many documents are in flight, so new work cannot be admitted. "
            "Retry once document storage is healthy."
        ) or (
            detail.startswith("Pipeline is fenced pending recovery: ")
            and detail.endswith(" All mutations are refused until the workspace is recovered or force-reset.")
        )
    return False


def base_url(value):
    """Validate and normalize the configured LightRAG base URL."""
    if not isinstance(value, str) or not value.strip():
        raise LightRAGError("LightRAG base URL is required")
    text = value.strip()
    if any(ord(character) <= 0x20 or ord(character) == 0x7F for character in text):
        raise LightRAGError("LightRAG base URL contains whitespace or control characters")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LightRAGError("LightRAG base URL must be an http or https URL with a host")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise LightRAGError("LightRAG base URL must not carry credentials, a query or a fragment")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise LightRAGError("LightRAG base URL has an invalid port")
    return text.rstrip("/")


def _checked_key(value):
    key = value.strip()
    if not key:
        return None
    if not key.isascii() or any(not 0x21 <= ord(character) <= 0x7E for character in key):
        raise LightRAGError("LightRAG API key must be one printable ASCII word")
    return key


def _seconds(raw, default, name):
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        raise LightRAGError(f"{name} must be a positive number of seconds") from None
    if not math.isfinite(value) or value <= 0:
        raise LightRAGError(f"{name} must be a positive number of seconds")
    return value


def named_document_id(file_source):
    """LightRAG v1.5.8 derives IDs for named text uploads from the canonical flat filename."""
    return "doc-" + hashlib.md5(file_source.encode("utf-8"), usedforsecurity=False).hexdigest()


def _verify_named_document(row, file_source, track_id, header):
    if not isinstance(row, dict) or row.get("file_path") != file_source:
        raise LightRAGError("remote file_path does not match the recorded file_source")
    if row.get("track_id") != track_id:
        raise LightRAGError("LightRAG document belongs to another track")
    if row.get("id") != named_document_id(file_source):
        raise LightRAGError("LightRAG document id disagrees with its filename")
    summary = row.get("content_summary")
    if not header or not isinstance(summary, str) or not summary.startswith(header):
        raise LightRAGError("matching LightRAG filename has a different document header")


def _normalized_document(document):
    if not isinstance(document, dict):
        raise LightRAGError("LightRAG track status holds a document that is not an object")
    identifier = document.get("id")
    status = document.get("status")
    if not isinstance(identifier, str) or not identifier:
        raise LightRAGError("LightRAG document has no id")
    if not isinstance(status, str) or status.lower() not in DOCUMENT_STATUSES:
        raise LightRAGError("LightRAG document has an unknown status")
    error = document.get("error_msg")
    return {
        "id": identifier,
        "status": status.lower(),
        "error": error if isinstance(error, str) and error else None,
        "file_path": document.get("file_path") if isinstance(document.get("file_path"), str) else None,
    }


class LightRAGClient:
    """The LightRAG HTTP endpoints one knowledge network rebuild uses."""

    def __init__(
        self,
        base_url_value,
        *,
        api_key=None,
        key_command=None,
        timeout=DEFAULT_TIMEOUT,
        poll_timeout=DEFAULT_POLL_TIMEOUT,
        poll_interval=DEFAULT_POLL_INTERVAL,
    ):
        self.base_url = base_url(base_url_value)
        self.timeout = float(timeout)
        self.poll_timeout = float(poll_timeout)
        self.poll_interval = float(poll_interval)
        if not self.timeout > 0 or not self.poll_timeout > 0 or not self.poll_interval > 0:
            raise LightRAGError("LightRAG timeouts and the poll interval must be positive")
        if key_command is not None:
            try:
                self._api_key = read_key(tuple(key_command))
            except ModelError as error:
                raise LightRAGError(f"LightRAG key command failed: {error.detail}") from None
        else:
            self._api_key = _checked_key(api_key) if api_key else None
        # No ambient proxy: the knowledge network service talks to a loopback LightRAG.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def from_env(cls, env=None):
        values = os.environ if env is None else env
        configured = values.get("LORE_LIBRARY_LIGHTRAG_URL", "").strip()
        if not configured:
            raise LightRAGError("LORE_LIBRARY_LIGHTRAG_URL is not configured")
        command_text = values.get("LORE_LIBRARY_LIGHTRAG_KEY_COMMAND", "").strip()
        command = None
        if command_text:
            try:
                command = tuple(shlex.split(command_text))
            except ValueError:
                raise LightRAGError("LORE_LIBRARY_LIGHTRAG_KEY_COMMAND is not a readable command") from None
            if not command:
                raise LightRAGError("LORE_LIBRARY_LIGHTRAG_KEY_COMMAND is not a readable command")
        key = values.get("LORE_LIBRARY_LIGHTRAG_KEY", "").strip()
        timeout = _seconds(
            values.get("LORE_LIBRARY_LIGHTRAG_TIMEOUT_S"), DEFAULT_TIMEOUT, "LORE_LIBRARY_LIGHTRAG_TIMEOUT_S"
        )
        poll_timeout = _seconds(
            values.get("LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S"),
            DEFAULT_POLL_TIMEOUT,
            "LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S",
        )
        return cls(
            configured,
            api_key=None if command else key or None,
            key_command=command,
            timeout=timeout,
            poll_timeout=poll_timeout,
        )

    def _request(self, method, path, payload=None):
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self._api_key is not None:
            headers["X-API-Key"] = self._api_key
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            body = _error_body(error)
            detail = " ".join(body.split())[:300] or "no response body"
            error_type = LightRAGError
            if method == "POST" and path == "/documents/text" and _before_text_enqueue(error.code, body):
                error_type = TextInsertRejected
            raise error_type(
                f"LightRAG HTTP {error.code} on {method} {path}: {detail}", status=error.code
            ) from None
        except (TimeoutError, urllib.error.URLError, OSError) as error:
            raise LightRAGError(
                f"LightRAG request failed on {method} {path}: {type(error).__name__}"
            ) from None
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise LightRAGError("LightRAG returned a response that is not valid JSON") from None

    def insert_text(self, text, file_source):
        """Submit one text document and return LightRAG's ``track_id``."""
        if not isinstance(text, str) or not text.strip():
            raise LightRAGError("LightRAG text document is empty")
        if not isinstance(file_source, str) or not file_source:
            raise LightRAGError("LightRAG file_source is required")
        response = self._request("POST", "/documents/text", {"text": text, "file_source": file_source})
        if not isinstance(response, dict):
            raise LightRAGError("LightRAG returned an invalid insert response")
        track_id = response.get("track_id")
        if response.get("status") != "success" or not isinstance(track_id, str) or not track_id:
            raise LightRAGError(f"LightRAG refused the document ({response.get('status')})")
        return track_id

    def track_status(self, track_id, *, file_source=None, header=None):
        """The documents LightRAG associates with ``track_id``."""
        path = "/documents/track_status/" + urllib.parse.quote(track_id, safe="")
        response = self._request("GET", path)
        if not isinstance(response, dict) or not isinstance(response.get("documents"), list):
            raise LightRAGError("LightRAG returned an invalid track status response")
        if file_source is not None:
            if response.get("track_id") != track_id:
                raise LightRAGError("LightRAG response belongs to another track")
            for row in response["documents"]:
                _verify_named_document(row, file_source, track_id, header)
        return [_normalized_document(document) for document in response["documents"]]

    def find_track(self, file_source, expected_header):
        """Recover a lost submission response by its exact, network-unique filename."""
        page = 1
        while True:
            result = self._request("POST", "/documents/paginated", {"page": page, "page_size": 100})
            if not isinstance(result, dict) or not isinstance(result.get("documents"), list):
                raise LightRAGError("invalid LightRAG document list")
            for row in result["documents"]:
                if not isinstance(row, dict):
                    raise LightRAGError("invalid LightRAG document")
                if row.get("file_path") == file_source:
                    track = row.get("track_id")
                    if not isinstance(track, str) or not track:
                        raise LightRAGError("matching LightRAG document has no track")
                    _verify_named_document(row, file_source, track, expected_header)
                    return track
            pagination = result.get("pagination")
            if not isinstance(pagination, dict) or type(pagination.get("has_next")) is not bool:
                raise LightRAGError("invalid LightRAG document pagination")
            if not pagination["has_next"]:
                return None
            if pagination.get("page") != page or not result["documents"]:
                raise LightRAGError("LightRAG document pagination did not advance")
            page += 1

    def wait_processed(self, track_id, *, timeout=None, file_source=None, header=None, on_verified=None):
        """Wait for the one document of ``track_id``; return its terminal outcome."""
        deadline = time.monotonic() + (self.poll_timeout if timeout is None else timeout)
        while True:
            documents = self.track_status(track_id, file_source=file_source, header=header)
            if len(documents) > 1:
                raise LightRAGError("LightRAG track holds more than one document")
            if documents:
                document = documents[0]
                if on_verified is not None:
                    on_verified()
                    on_verified = None
                if document["status"] == TERMINAL_FAILED:
                    return {
                        "status": TERMINAL_FAILED,
                        "document_id": document["id"],
                        "error": document["error"] or "processing failed",
                    }
                if document["status"] == TERMINAL_PROCESSED:
                    return {"status": TERMINAL_PROCESSED, "document_id": document["id"], "error": None}
                if document["status"] == "deleting":
                    raise LightRAGError("LightRAG document is being deleted during processing")
            if time.monotonic() >= deadline:
                raise LightRAGError("LightRAG processing timed out")
            time.sleep(self.poll_interval)

    def delete_document(
        self, document_id, *, track_id, file_source=None, header=None, on_started=None, retry_busy=True
    ):
        """Delete one document and wait until LightRAG no longer lists it under its track."""
        if not isinstance(document_id, str) or not document_id:
            raise LightRAGError("a LightRAG document id is required for deletion")
        if not isinstance(track_id, str) or not track_id:
            raise LightRAGError("a LightRAG track id is required to verify deletion")
        deadline = time.monotonic() + self.poll_timeout
        body = {"doc_ids": [document_id], "delete_file": False, "delete_llm_cache": False}
        while True:
            response = self._request("DELETE", "/documents/delete_document", body)
            if not isinstance(response, dict):
                raise LightRAGError("LightRAG returned an invalid delete response")
            status = response.get("status")
            if status == "deletion_started":
                if on_started is not None:
                    if response.get("doc_id") != document_id:
                        raise LightRAGError("LightRAG acknowledged deletion of a different document")
                    on_started()
                break
            if status == "busy" and retry_busy and time.monotonic() < deadline:
                time.sleep(self.poll_interval)
                continue
            raise LightRAGError(f"LightRAG refused to delete the document ({status})")
        while time.monotonic() < deadline:
            remaining = self.track_status(track_id, file_source=file_source, header=header)
            if all(document["id"] != document_id for document in remaining):
                if file_source is None:
                    return
                listed = self.find_track(file_source, header)
                if listed is None:
                    return
                if listed != track_id:
                    raise LightRAGError("LightRAG filename moved to another track during deletion")
            time.sleep(self.poll_interval)
        raise LightRAGError("LightRAG deletion timed out")

    def graph_data(self, *, label="*", max_depth=3, max_nodes=1000):
        """Call ``GET /graphs`` and return the validated nodes, edges and truncation flag.

        LightRAG v1.5.8's public graph endpoint answers a ``GraphData`` object (``nodes`` with
        ``id``/``labels``/``properties`` and ``edges`` with ``source``/``target``/``properties``).
        """
        if not isinstance(label, str) or not label:
            raise LightRAGError("LightRAG graph label is required")
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or not 1 <= max_depth <= 3:
            raise LightRAGError("LightRAG graph max_depth must be an integer from 1 to 3")
        if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or not 1 <= max_nodes <= 1000:
            raise LightRAGError("LightRAG graph max_nodes must be an integer from 1 to 1000")
        query = urllib.parse.urlencode({"label": label, "max_depth": max_depth, "max_nodes": max_nodes})
        response = self._request("GET", f"/graphs?{query}")
        if not isinstance(response, dict):
            raise LightRAGError("LightRAG returned an invalid graph response")
        nodes = response.get("nodes")
        edges = response.get("edges")
        if not isinstance(nodes, list) or not isinstance(edges, list):
            raise LightRAGError("LightRAG graph response holds no nodes or edges")
        clean_nodes = []
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
                raise LightRAGError("LightRAG graph holds a node without an id")
            labels = node.get("labels")
            properties = node.get("properties")
            clean_nodes.append(
                {
                    "id": node["id"],
                    "labels": [item for item in labels if isinstance(item, str)]
                    if isinstance(labels, list)
                    else [],
                    "properties": properties if isinstance(properties, dict) else {},
                }
            )
        clean_edges = []
        for edge in edges:
            if (
                not isinstance(edge, dict)
                or not isinstance(edge.get("source"), str)
                or not isinstance(edge.get("target"), str)
            ):
                raise LightRAGError("LightRAG graph holds an edge without source and target")
            properties = edge.get("properties")
            clean_edges.append(
                {
                    "source": edge["source"],
                    "target": edge["target"],
                    "properties": properties if isinstance(properties, dict) else {},
                }
            )
        truncated = response.get("is_truncated")
        return {
            "nodes": clean_nodes,
            "edges": clean_edges,
            "truncated": truncated if isinstance(truncated, bool) else False,
        }

    def query_data(self, query, *, mode="mix", top_k=None):
        """Call ``POST /query/data`` and return the validated response."""
        if not isinstance(query, str) or not query.strip():
            raise LightRAGError("LightRAG query is empty")
        if mode not in QUERY_MODES:
            raise LightRAGError(f"unknown LightRAG query mode: {mode}")
        payload = {
            "query": query,
            "mode": mode,
            "include_references": True,
            "include_chunk_content": True,
            "stream": False,
        }
        if top_k is not None:
            if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 200:
                raise LightRAGError("LightRAG top_k must be an integer from 1 to 200")
            payload["top_k"] = top_k
        response = self._request("POST", "/query/data", payload)
        if not isinstance(response, dict):
            raise LightRAGError("LightRAG returned an invalid query response")
        if response.get("status") != "success":
            raise LightRAGError(f"LightRAG query failed ({response.get('status')})")
        if not isinstance(response.get("data"), dict):
            raise LightRAGError("LightRAG query response has no data object")
        return response


def _error_body(error):
    try:
        return error.read(601).decode("utf-8", errors="replace")
    except Exception:
        return ""
