"""Query materials, return to the source and answer with provenance (issue #151).

LightRAG finds candidate materials through ``POST /query/data``. This module maps every returned
``file_source`` back to a document of the current build (issue #150), resolves that document
through the approved source mappings of the selected network (issue #149), reads the live
original from its library and checks identity, version, digest, content, line range and that the
source version is effective for every current network (#472, #474). Only material that passes
these checks is shown to the model. Unapproved, ineffective, removed, unmapped or
version-mismatched material is rejected and named; when no material remains, the answer says so
and no model is called.

LightRAG v1.5.8 returns flat ``file_source`` names (the rebuild feeds network-unique names) and
may join the several documents of one entity or relationship with ``<SEP>``; every segment is
mapped and trusted, or the whole item is rejected. Evidence is organised, rendered and its answer
markers checked with ``files_ask``'s organisation and ``HttpModel``/credential call, so every
reference points back to the library, source, version and line range it came from.
"""

import hashlib
import posixpath
import time
from dataclasses import dataclass, field
from datetime import date

from lore_library import files_ask, frontmatter
from lore_library.citations import CitationError, check_citation, parse_article, verify_article
from lore_library.config import connect_database
from lore_library.files_ask import ADraft, EDraft
from lore_library.frontmatter import FrontmatterError
from lore_library.knowledge.llm import HttpModel, ModelError, ModelRequest
from lore_library.library_disk import LibraryError
from lore_library.network.lightrag import LightRAGError
from lore_library.network.rebuild import (
    CHUNK_SEPARATOR,
    NetworkIndexService,
    network_uuid,
    strip_index_header,
)
from lore_library.network.service import NetworkError, NetworkService
from lore_library.source_view import read_lines

SECTIONS = ("chunks", "references", "entities", "relationships")
INSUFFICIENT_ANSWER = files_ask.INSUFFICIENT_ANSWER
FAILED_ANSWER = files_ask.FAILED_ANSWER
UNAVAILABLE_ANSWER = "知识网查询暂时不可用，没有生成回答。"


class _Rejection(Exception):
    """One item or document cannot be verified; ``reason`` is the stable code and detail."""

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


@dataclass
class _Source:
    """One verified build document, ready to locate fragments and render evidence."""

    document: dict
    library: object
    library_id: str
    library_name: str
    library_title: str
    kind: str
    path: str
    source_id: str | None
    version: int
    content_sha256: str
    title: str
    fields: dict
    status: str
    record: dict | None
    mapping: dict | None
    body: str
    article: object | None = None
    citations: list = field(default_factory=list)


def _split_file_sources(value):
    """The ``file_source`` segments of one LightRAG value, or ``None`` when it names none."""
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, list) and all(isinstance(part, str) for part in value):
        raw = value
    else:
        return None
    parts = []
    for part in raw:
        if not part.strip():
            return None
        for segment in part.split(CHUNK_SEPARATOR):
            segment = segment.strip()
            if not segment:
                return None
            parts.append(segment)
    return list(dict.fromkeys(parts)) or None


def _chunk_sources(data):
    """The map of each chunk id to the ``file_sources`` its ``file_path`` names."""
    chunks = data.get("chunks")
    chunks = [] if chunks is None else chunks
    if not isinstance(chunks, list):
        raise NetworkError("index-untrusted", "LightRAG returned a malformed chunks section")
    sources = {}
    for chunk in chunks:
        if not isinstance(chunk, dict):
            raise NetworkError("index-untrusted", "LightRAG returned a malformed chunks item")
        chunk_id = chunk.get("chunk_id")
        parts = _split_file_sources(chunk.get("file_path"))
        if isinstance(chunk_id, str) and chunk_id and parts:
            sources[chunk_id] = parts
    return sources


def _entry_sources(entry, chunk_sources):
    """Every ``file_source`` named by one retrieval item, through ``file_path`` or ``source_id``."""
    if entry.get("file_path") is not None:
        direct = _split_file_sources(entry.get("file_path"))
        if direct is not None:
            return direct
    raw_ids = entry.get("source_id")
    identifiers = []
    if isinstance(raw_ids, str):
        identifiers = [part.strip() for part in raw_ids.split(CHUNK_SEPARATOR) if part.strip()]
    elif isinstance(raw_ids, list):
        for part in raw_ids:
            if isinstance(part, str):
                identifiers.extend(piece.strip() for piece in part.split(CHUNK_SEPARATOR) if piece.strip())
    if not identifiers:
        return None
    found = []
    for identifier in identifiers:
        if identifier not in chunk_sources:
            return None
        found.extend(chunk_sources[identifier])
    return list(dict.fromkeys(found)) or None


def _locate_fragment(body, content):
    """Where ``content`` lies in ``body`` as body line numbers; a trailing newline may differ."""
    if not isinstance(content, str) or not content.strip():
        return None
    target = content.rstrip("\n")
    candidate = body.rstrip("\n")
    if not target or target not in candidate:
        return None
    offset = candidate.find(target)
    start_line = candidate.count("\n", 0, offset) + 1
    end_line = start_line + target.count("\n")
    return {"text": candidate[offset : offset + len(target)], "start_line": start_line, "end_line": end_line}


def _question(value):
    if not isinstance(value, str):
        raise NetworkError("invalid-input", "question is required text")
    question = value.strip()
    if not 1 <= len(question) <= files_ask.QUESTION_MOST or "\0" in question:
        raise NetworkError("invalid-input", "question is 1 to 2000 characters")
    return question


class NetworkQueryService:
    """Query a knowledge network's index, verify every material at its source and answer.

    ``conninfo``, ``libraries`` and ``lightrag`` are those of ``NetworkIndexService``; ``model``
    is an optional ``Model`` (``HttpModel.from_env()`` when omitted).
    """

    def __init__(self, conninfo, libraries, lightrag, model=None):
        self.conninfo = conninfo
        self.libraries = libraries
        self.lightrag = lightrag
        self.model = model
        self.network = NetworkService(conninfo, libraries)

    # -- the trusted build of the current generation ----------------------------------------

    def _build(self, network_id):
        network = network_uuid(network_id)
        self.network.list_libraries(str(network))
        with connect_database(self.conninfo) as conn:
            if conn.execute("SELECT 1 FROM public.network WHERE id = %s", (network,)).fetchone() is None:
                raise NetworkError("network-not-found", str(network))
            row = conn.execute(
                "SELECT id::text, generation, status FROM public.network_index_build "
                "WHERE network_id = %s ORDER BY generation DESC LIMIT 1",
                (network,),
            ).fetchone()
            if row is None or row[2] != "succeeded":
                raise NetworkError("index-paused", "the knowledge network index is not ready")
            documents = [
                {
                    "item_key": one[0],
                    "kind": one[1],
                    "library_id": one[2],
                    "source_id": one[3],
                    "path": one[4],
                    "content_sha256": one[5],
                    "file_source": one[6],
                }
                for one in conn.execute(
                    "SELECT item_key, kind, library_id, source_id, path, content_sha256, file_source "
                    "FROM public.network_index_document "
                    "WHERE build_id = %s AND status = 'processed' AND deleted_at IS NULL "
                    "ORDER BY item_key",
                    (row[0],),
                ).fetchall()
            ]
        selected = {entry["library_id"] for entry in self.network.list_libraries(str(network))}
        all_mappings = self.network.list_mappings(str(network))
        return {
            "build_id": row[0],
            "generation": row[1],
            "documents": {document["file_source"]: document for document in documents},
            "selected": selected,
            "mappings": {(mapping["library_id"], mapping["source_id"]): mapping for mapping in all_mappings},
            "paths": {(mapping["library_id"], mapping["path"]): mapping for mapping in all_mappings},
            "approved_paths": {
                (mapping["library_id"], mapping["path"]): mapping
                for mapping in all_mappings
                if mapping["status"] == "approved"
            },
        }

    # -- verification of one build document -------------------------------------------------

    def _library_info(self, library_id, cache):
        if library_id not in cache:
            try:
                library = self.libraries.get(library_id)
            except LibraryError as error:
                raise _Rejection("library-unavailable", f"{library_id}: {error.reason}") from None
            config = library.config()
            name = library.path.name
            cache[library_id] = (library, name, config.get("title") or name)
        return cache[library_id]

    def _verify_raw_mapping(self, library, mapping):
        source_id = mapping["source_id"]
        try:
            record = library.record(source_id)
        except LibraryError as error:
            raise _Rejection("removed", f"source {source_id}: {error.reason}") from None
        if record["status"] != "current":
            raise _Rejection("source-not-current", f"{mapping['path']}: {record['status']}")
        if record["path"] != mapping["path"]:
            raise _Rejection("source-moved", f"{mapping['path']} is now {record['path']}")
        live_version = library.source_versions().get(record["path"], library.revision())
        if mapping["version"] != live_version:
            raise _Rejection(
                "version-mismatch",
                f"{mapping['path']}: mapped at version {mapping['version']}, library is at {live_version}",
            )
        try:
            body_bytes = library.source(source_id)
        except LibraryError as error:
            raise _Rejection("removed", f"source {source_id}: {error.reason}") from None
        digest = hashlib.sha256(body_bytes).hexdigest()
        if digest != mapping["content_sha256"] or digest != record["content_sha256"]:
            raise _Rejection("content-mismatch", f"{mapping['path']}: digest differs from the mapping")
        try:
            body = body_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise _Rejection("content-mismatch", f"{mapping['path']}: body is not UTF-8") from None
        # Local approval does not make a source usable while another current network has not
        # approved this version (issue #474, reusing the admission of #472).
        if not self.network.source_approval(
            mapping["library_id"], source_id, mapping["version"]
        )["effective"]:
            raise _Rejection("source-not-effective", f"{mapping['path']}: not effective")
        return record, body, digest

    def _verified_document(self, file_source, build, cache):
        if file_source in cache:
            return cache[file_source]
        document = build["documents"].get(file_source)
        if document is None:
            raise _Rejection("mapping-missing", "document is outside the current build")
        if document["library_id"] not in build["selected"]:
            raise _Rejection("library-not-selected", document["library_id"])
        if document["kind"] == "relations":
            raise _Rejection("unverifiable-document", "relation summary has no original source lines")
        library, name, title = self._library_info(document["library_id"], cache.setdefault("libraries", {}))
        if document["kind"] == "raw":
            mapping = build["mappings"].get((document["library_id"], document["source_id"]))
            if mapping is None:
                raise _Rejection("mapping-missing", f"{document['path']}: no source mapping")
            if mapping["status"] != "approved":
                raise _Rejection("unapproved", f"{document['path']}: mapping is {mapping['status']}")
            if mapping["path"] != document["path"]:
                raise _Rejection("source-moved", f"{document['path']} is mapped as {mapping['path']}")
            record, body, digest = self._verify_raw_mapping(library, mapping)
            if digest != document["content_sha256"]:
                raise _Rejection("content-mismatch", f"{document['path']}: indexed digest differs")
            source = _Source(
                document=document,
                library=library,
                library_id=document["library_id"],
                library_name=name,
                library_title=title,
                kind="raw",
                path=mapping["path"],
                source_id=mapping["source_id"],
                version=mapping["version"],
                content_sha256=digest,
                title=mapping["title"] or record["title"],
                fields=record.get("frontmatter", {}),
                status=record["status"],
                record=record,
                mapping=mapping,
                body=body,
            )
        elif document["kind"] == "wiki":
            source = self._verify_wiki(document, library, name, title, build)
        else:
            raise _Rejection("unverifiable-document", document["kind"])
        cache[file_source] = source
        return source

    def _verify_wiki(self, document, library, name, title, build):
        path = document["path"]
        try:
            full_text = library.read_bytes(path).decode("utf-8")
            head, _ = frontmatter.split(full_text)
            fields = frontmatter.load(head)
            article = parse_article(full_text, posixpath.dirname(path))
        except (LibraryError, UnicodeDecodeError, FrontmatterError, CitationError):
            raise _Rejection("unverifiable-document", f"{path}: article cannot be read") from None
        digest = hashlib.sha256(article.body.encode("utf-8")).hexdigest()
        if digest != document["content_sha256"]:
            raise _Rejection("content-mismatch", f"{path}: article differs from the indexed build")
        citations = []
        for citation in article.citations:
            mapping = build["paths"].get((document["library_id"], citation.path))
            if mapping is None:
                raise _Rejection("mapping-missing", f"{citation.path}: no source mapping")
            if mapping["status"] != "approved":
                raise _Rejection("unapproved", f"{citation.path}: mapping is {mapping['status']}")
            record, _, _ = self._verify_raw_mapping(library, mapping)
            try:
                raw = library.raw_source(citation.path)
            except LibraryError:
                raise _Rejection("removed", f"{citation.path}: source cannot be read") from None
            citations.append((citation, mapping, record, raw))
        by_path = {citation.path: raw for citation, _mapping, _record, raw in citations}
        result = verify_article(article, lambda source_path: by_path.get(source_path))
        if not result.ok:
            raise _Rejection("citation-verification-failed", f"{path}: a citation no longer verifies")
        status = fields.get("lore_status", "current")
        return _Source(
            document=document,
            library=library,
            library_id=document["library_id"],
            library_name=name,
            library_title=title,
            kind="wiki",
            path=path,
            source_id=None,
            version=library.revision(),
            content_sha256=digest,
            title=fields.get("title") or posixpath.basename(path),
            fields=fields,
            status=status if isinstance(status, str) else "current",
            record=None,
            mapping=None,
            body=article.body,
            article=article,
            citations=citations,
        )

    # -- live verification for the graph pages (issue #533) ----------------------------------

    def graph_verifier(self, network_id):
        """Whether each build document still verifies against its personal library.

        Returns ``verify(file_source) -> bool`` for ``graph.assemble_graph``: one build read and
        one verification cache are shared by every call, so one page request re-reads each
        document once. Raw documents re-check the record, version and digest like the query
        layer; wiki articles re-check the article digest and citations; a relations document
        re-checks that the relation rows the library holds now are still the indexed rows.
        """
        build = self._build(network_id)
        cache = {}
        reindex = NetworkIndexService(self.conninfo, self.libraries, None)

        def verify(file_source):
            document = build["documents"].get(file_source)
            if document is None:
                return False
            if file_source not in cache:
                try:
                    if document["kind"] == "relations":
                        self._verify_relations_document(document, build, reindex)
                    else:
                        self._verified_document(file_source, build, cache)
                    cache[file_source] = True
                except (_Rejection, NetworkError):
                    cache[file_source] = False
            return cache[file_source]

        return verify

    def _verify_relations_document(self, document, build, reindex):
        """The relations document still holds exactly the rows the build indexed."""
        if document["library_id"] not in build["selected"]:
            raise _Rejection("library-not-selected", document["library_id"])
        mappings = [
            mapping
            for (library_id, _source_id), mapping in build["mappings"].items()
            if library_id == document["library_id"] and mapping["status"] == "approved"
        ]
        items = reindex.library_items(document["library_id"], mappings)
        for item in items:
            if item.kind == "relations" and item.path == document["path"]:
                digest = hashlib.sha256(item.text.encode("utf-8")).hexdigest()
                if digest == document["content_sha256"]:
                    return
                raise _Rejection(
                    "content-mismatch", f"{document['path']}: relation rows differ from the indexed build"
                )
        raise _Rejection("removed", f"{document['path']}: no relation rows remain")

    # -- evidence built from verified documents ---------------------------------------------

    def _make_e(
        self,
        *,
        library_id,
        library_name,
        library_title,
        mapping,
        record,
        status,
        fragment,
        cited_by,
        origin,
        page=None,
    ):
        path = mapping["path"]
        excerpt = {
            "library_id": library_id,
            "source_id": mapping["source_id"],
            "version": mapping["version"],
            "path": path,
            "title": mapping["title"] or record["title"],
            "type": path.split("/")[1] if path.count("/") >= 2 else "",
            "status": status,
            "start_line": fragment["start_line"],
            "end_line": fragment["end_line"],
            "file_line_start": fragment.get(
                "file_line_start", fragment["start_line"] + record["line_offset"]
            ),
            "page": page,
            "text": fragment["text"],
            "content_sha256": mapping["content_sha256"],
            "filename": record.get("filename"),
            "line_count": record.get("line_count"),
            "summary": mapping.get("summary"),
            "valid_from": record.get("frontmatter", {}).get("lore_valid_from"),
            "valid_until": record.get("frontmatter", {}).get("lore_valid_until"),
            "cited_by": [dict(item) for item in cited_by],
        }
        return EDraft(
            provisional="",
            origin=origin,
            library=None,
            library_id=library_id,
            library_name=library_name,
            library_title=library_title,
            excerpt=excerpt,
            fields=record.get("frontmatter", {}),
        )

    def _chunk_evidence(self, source, content):
        if isinstance(content, str):
            content = strip_index_header(content, source.document["file_source"])
        fragment = _locate_fragment(source.body, content)
        if source.kind == "raw":
            if fragment is None:
                raise _Rejection("content-mismatch", f"{source.path}: fragment not in the original")
            draft = self._make_e(
                library_id=source.library_id,
                library_name=source.library_name,
                library_title=source.library_title,
                mapping=source.mapping,
                record=source.record,
                status=source.status,
                fragment=fragment,
                cited_by=(),
                origin="raw",
            )
            return [("E", draft)]
        if fragment is None:
            raise _Rejection("content-mismatch", f"{source.path}: fragment not in the article")
        file_start = source.article.body_start_line + fragment["start_line"] - 1
        file_end = file_start + fragment["end_line"] - fragment["start_line"]
        fields = source.fields
        article = ADraft(
            provisional="",
            library=source.library,
            library_id=source.library_id,
            library_name=source.library_name,
            library_title=source.library_title,
            path=source.path,
            title=source.title,
            category=fields.get("category") if isinstance(fields.get("category"), str) else None,
            confidence=fields.get("confidence") if isinstance(fields.get("confidence"), str) else None,
            updated=fields.get("updated") if isinstance(fields.get("updated"), str) else None,
            needs_recompile=str(fields.get("lore_needs_recompile", "")) == "true",
            fields=fields,
            body=fragment["text"],
            start_line=file_start,
            end_line=file_end,
        )
        return [("A", article), *self._citation_evidence(source)]

    def _citation_evidence(self, source):
        materials = []
        for citation, mapping, record, raw in source.citations:
            check = check_citation(citation, raw)
            if not check.ok:
                raise _Rejection("citation-verification-failed", f"{citation.path}: citation check failed")
            lines = read_lines(raw, citation.start_line, citation.end_line)
            fragment = {
                "start_line": citation.start_line,
                "end_line": citation.end_line,
                "file_line_start": check.file_line_start,
                "text": "\n".join(line.text for line in lines),
            }
            draft = self._make_e(
                library_id=source.library_id,
                library_name=source.library_name,
                library_title=source.library_title,
                mapping=mapping,
                record=record,
                status=raw.status,
                fragment=fragment,
                cited_by=[{"path": source.path, "key": citation.key}],
                origin="wiki",
                page=check.page,
            )
            materials.append(("E", draft))
        return materials

    # -- query materials --------------------------------------------------------------------

    def materials(self, network_id, query, *, mode="mix", top_k=None):
        """Call LightRAG and return the verified evidence of the current build."""
        network = network_uuid(network_id)
        question = _question(query)
        build = self._build(str(network))
        response = self.lightrag.query_data(question, mode=mode, top_k=top_k)
        # The membership can change while the remote call is in flight (issue #463): every
        # candidate is verified against the membership read after the response, so material
        # removed during the call is rejected instead of reaching the model.
        build["selected"] = {entry["library_id"] for entry in self.network.list_libraries(str(network))}
        data = response["data"]
        chunk_sources = _chunk_sources(data)
        cache = {}
        items = []
        evidence = []
        seen = set()
        for section in SECTIONS:
            entries = data.get(section)
            entries = [] if entries is None else entries
            if not isinstance(entries, list):
                raise NetworkError("index-untrusted", f"LightRAG returned a malformed {section} section")
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    raise NetworkError("index-untrusted", f"LightRAG returned a malformed {section} item")
                item = {
                    "section": section,
                    "index": index,
                    "text": entry.get("content") or entry.get("description") or "",
                    "file_sources": [],
                    "provenance": [],
                }
                try:
                    sources = _entry_sources(entry, chunk_sources)
                    if sources is None:
                        raise _Rejection("mapping-missing", "item names no known document")
                    item["file_sources"] = list(sources)
                    verified = [self._verified_document(one, build, cache) for one in sources]
                    item["provenance"] = [_provenance(one) for one in verified]
                    if section == "chunks":
                        if len(verified) != 1:
                            raise _Rejection("mapping-missing", "a chunk must come from one document")
                        for kind, material in self._chunk_evidence(verified[0], entry.get("content")):
                            key = _material_key(kind, material)
                            if key not in seen:
                                seen.add(key)
                                evidence.append((kind, material))
                    item["status"] = "accepted"
                except _Rejection as rejection:
                    item["status"] = "rejected"
                    item["reason"] = rejection.reason
                    item["detail"] = rejection.detail
                items.append(item)
        return {
            "network_id": str(network),
            "build_id": build["build_id"],
            "generation": build["generation"],
            "status": "mapped" if evidence else "empty",
            "single_library": len(build["selected"]) == 1,
            "items": items,
            "evidence": evidence,
            "rejected": [item for item in items if item["status"] == "rejected"],
        }

    # -- the answer -------------------------------------------------------------------------

    def ask(
        self,
        network_id,
        question,
        *,
        mode="mix",
        top_k=None,
        model=None,
        evidence_chars=None,
        today=None,
    ):
        """Find materials, verify them, let the model answer and check every citation marker."""
        started = time.monotonic()
        question = _question(question)
        try:
            found = self.materials(network_id, question, mode=mode, top_k=top_k)
        except NetworkError as error:
            if error.reason != "index-paused":
                raise
            return self._response(
                network_id,
                question,
                "failed",
                UNAVAILABLE_ANSWER,
                [],
                [],
                started,
                failure=(error.reason, error.detail),
            )
        except LightRAGError as error:
            return self._response(
                network_id,
                question,
                "failed",
                UNAVAILABLE_ANSWER,
                [],
                [],
                started,
                failure=("runtime-unavailable", str(error)),
            )
        except LibraryError as error:
            return self._response(
                network_id,
                question,
                "failed",
                FAILED_ANSWER,
                [],
                [],
                started,
                failure=("library-error", error.reason),
            )
        if not found["evidence"]:
            return self._response(
                network_id,
                question,
                "insufficient_evidence",
                INSUFFICIENT_ANSWER,
                [],
                [],
                started,
                found=found,
            )
        if model is None:
            model = self.model
        if model is None:
            try:
                model = HttpModel.from_env()
            except ModelError as error:
                return self._response(
                    network_id,
                    question,
                    "failed",
                    FAILED_ANSWER,
                    [],
                    [],
                    started,
                    failure=(error.code, error.detail),
                    found=found,
                )
        if evidence_chars is None:
            evidence_chars = files_ask.ask_settings()[1]
        current = date.today() if today is None else today
        return self._answer_with_model(network_id, question, found, model, evidence_chars, current, started)

    def _answer_with_model(self, network_id, question, found, model, budget, current, started):
        multi = not found["single_library"]
        accepted = []
        skipped = []
        e_count = a_count = 0
        date_line = f"今天是 {current.isoformat()}。"
        question_line = f"问题：{question}"
        for kind, material in found["evidence"]:
            number = e_count + 1 if kind == "E" else a_count + 1
            block = _render(kind, material, number, multi)
            if _fits(block, accepted, budget, date_line, question_line):
                if kind == "E":
                    e_count = number
                else:
                    a_count = number
                accepted.append((kind, material, number, block))
            else:
                skipped.append(number)
        if not accepted:
            return self._response(
                network_id,
                question,
                "insufficient_evidence",
                INSUFFICIENT_ANSWER,
                [],
                [],
                started,
                found=found,
                skipped=skipped,
            )
        e_by_number = {number: material for kind, material, number, _ in accepted if kind == "E"}
        a_by_number = {number: material for kind, material, number, _ in accepted if kind == "A"}
        blocks = [block for _, _, _, block in accepted]
        prompt = files_ask._render_user(date_line, question_line, blocks)
        system = files_ask.SYSTEM_PROMPT
        usages = []
        calls = 0
        failure = None
        payload = None
        used_e = []
        used_a = []
        second_no_marker = False
        current_prompt = prompt
        while True:
            calls += 1
            try:
                reply = model.complete(
                    ModelRequest(
                        system=system,
                        prompt=current_prompt,
                        max_output_tokens=files_ask.MODEL_OUTPUT_TOKENS,
                        label="network-ask" if calls == 1 else "network-ask:retry",
                    )
                )
            except ModelError as error:
                usages.append(files_ask.failed_usage(error))
                failure = (error.code, error.detail)
                break
            usages.append(reply.usage)
            payload, errors, used_e, used_a = files_ask._validate(
                reply.text, len(e_by_number), len(a_by_number)
            )
            if not errors:
                break
            if calls >= 2:
                if errors and all(error.startswith("no-marker") for error in errors):
                    second_no_marker = True
                    used_e, used_a = [], []
                    break
                failure = ("invalid-output", "；".join(errors))
                break
            current_prompt = (
                prompt
                + "\n\n上一次的回答（最多 4000 个字符）：\n"
                + reply.text[: files_ask.RETRY_CHARS]
                + "\n\n上一次输出的错误：\n"
                + "\n".join(f"- {error}" for error in errors)
            )
        if failure is not None:
            return self._response(
                network_id,
                question,
                "failed",
                FAILED_ANSWER,
                [],
                [],
                started,
                failure=failure,
                found=found,
                skipped=skipped,
                model_calls=calls,
                usage=files_ask._usage(usages),
            )
        # The membership can change while the model call is in flight (issue #463): an answer
        # citing material no longer selected is discarded and no answer is delivered.
        try:
            selected = {entry["library_id"] for entry in self.network.list_libraries(str(network_id))}
        except NetworkError:
            selected = set()
        if any(
            material.library_id not in selected for material in [*e_by_number.values(), *a_by_number.values()]
        ):
            payload = {"status": "insufficient_evidence", "answer": "", "missing": None}
            used_e, used_a, second_no_marker = [], [], False
            e_by_number, a_by_number = {}, {}
        if payload is None:
            payload = {"status": "insufficient_evidence", "answer": "", "missing": None}
        if used_e:
            status = "grounded"
            answer = payload["answer"]
            missing = payload.get("missing")
            references = [
                {"evidence_id": f"E{number}", **e_by_number[number].excerpt} for number in sorted(used_e)
            ]
            articles = [_article_ref(a_by_number[number]) for number in sorted(used_a)]
            layer = "raw" if all(item.origin == "raw" for item in e_by_number.values()) else "wiki"
        elif payload["status"] == "insufficient_evidence" or second_no_marker:
            status = "insufficient_evidence"
            answer = INSUFFICIENT_ANSWER
            missing = payload.get("missing")
            references, articles, layer = [], [], None
        elif used_a:
            status = "article_only"
            answer = payload["answer"]
            missing = payload.get("missing")
            references = []
            articles = [_article_ref(a_by_number[number]) for number in sorted(used_a)]
            layer = "wiki"
        else:
            status = "insufficient_evidence"
            answer = INSUFFICIENT_ANSWER
            missing = payload.get("missing")
            references, articles, layer = [], [], None
        response = self._response(
            network_id,
            question,
            status,
            answer,
            references,
            articles,
            started,
            found=found,
            skipped=skipped,
            missing=missing,
            layer=layer,
            model_calls=calls,
            usage=files_ask._usage(usages),
        )
        response["evidence"] = [
            {"evidence_id": f"E{number}", **draft.excerpt} for number, draft in sorted(e_by_number.items())
        ]
        return response

    def _response(
        self,
        network_id,
        question,
        status,
        answer,
        references,
        articles,
        started,
        *,
        found=None,
        skipped=None,
        missing=None,
        layer=None,
        failure=None,
        model_calls=0,
        usage=None,
    ):
        response = {
            "network_id": str(network_id),
            "question": question,
            "grounding_status": status,
            "answer": answer,
            "references": references,
            "articles": articles,
            "evidence": [],
            "evidence_layer": layer,
            "missing": missing,
            "failure_reason": failure[0] if failure else None,
            "failure_detail": failure[1] if failure else None,
            "model_calls": model_calls,
            "usage": usage or files_ask._usage([]),
            "duration_s": round(time.monotonic() - started, 1),
            "run_ok": failure is None,
            "skipped": skipped or [],
            "items": found["items"] if found else [],
            "rejected": found["rejected"] if found else [],
        }
        if found:
            response["build_id"] = found["build_id"]
            response["generation"] = found["generation"]
            response["status"] = found["status"]
        return response


def _provenance(source):
    return {
        "library_id": source.library_id,
        "library_name": source.library_name,
        "library_title": source.library_title,
        "kind": source.kind,
        "source_id": source.source_id,
        "path": source.path,
        "version": source.version,
        "content_sha256": source.content_sha256,
    }


def _material_key(kind, material):
    if kind == "A":
        return ("A", material.library_id, material.path, material.start_line, material.end_line)
    excerpt = material.excerpt
    return (
        "E",
        excerpt["library_id"],
        excerpt["source_id"],
        excerpt["start_line"],
        excerpt["end_line"],
        tuple(sorted((item.get("path"), item.get("key")) for item in excerpt.get("cited_by", []))),
    )


def _render(kind, material, number, multi):
    if kind == "A":
        return files_ask._render_a(material, number)
    return files_ask._render_e(material, number, lambda _draft: str(number), multi)


def _fits(block, accepted, budget, date_line, question_line):
    blocks = [entry[3] for entry in accepted] + [block]
    prompt = files_ask._render_user(date_line, question_line, blocks)
    return len(files_ask.SYSTEM_PROMPT) + len(prompt) <= budget


def _article_ref(adraft):
    return {
        "library_id": adraft.library_id,
        "path": adraft.path,
        "title": adraft.title,
        "start_line": adraft.start_line,
        "end_line": adraft.end_line,
    }
