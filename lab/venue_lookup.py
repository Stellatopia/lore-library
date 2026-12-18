"""Approved, single-line venue facts from two independent library HTTP endpoints."""

import re
import tempfile
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from query import QueryError


@dataclass(frozen=True)
class Locator:
    """Network metadata. No copies of personal originals."""

    library: str
    source_id: str
    filename: str
    version: int
    content_sha256: str
    line: int

    @classmethod
    def from_source(cls, meta, line):
        return cls(meta["library_id"], meta["id"], meta["filename"], meta["version"], meta["sha256"], line)

    def reference(self):
        if any(str(UUID(v)) != v for v in (self.library, self.source_id)):
            raise ValueError("invalid identity")
        if not re.fullmatch("[0-9a-f]{64}", self.content_sha256):
            raise ValueError("invalid digest")
        if any(type(v) is not int or v < 1 for v in (self.version, self.line)):
            raise ValueError("invalid source position")
        return dict(
            library_id=self.library,
            source_id=self.source_id,
            filename=self.filename,
            version=self.version,
            content_sha256=self.content_sha256,
            start_line=self.line,
            end_line=self.line,
        )


@dataclass(frozen=True)
class _Line:
    library: str
    filename: str
    locator: Locator
    text: str

    def ref(self, line):
        if line != 1:
            raise ValueError("only one approved line")
        return self.locator.reference()


def _resolve(request, locator):
    ref = locator.reference()
    fields = {k: v for k, v in ref.items() if k not in ("filename", "library_id")}
    result = request(f"/v1/libraries/{locator.library}/sources/resolve", {"source_ref": fields})
    if (
        result.get("status") != "resolved"
        or result.get("content_hash_verified") is not True
        or any(type(result.get(k)) is not type(v) or result[k] != v for k, v in ref.items())
    ):
        return None
    text = result.get("text")
    if type(text) is not str or len(text.splitlines()) != 1:
        return None
    return _Line(locator.library, locator.filename, locator, text)


async def compare_served(service, question, request, requested=None):
    """Compare the same scoped QMD query and curated LightRAG edges.

    The host binds request to an authorized reader. Rebuild in a temporary
    workspace from current verified lines; a stale index is never reopened.
    """
    start = monotonic()
    ranks = {}
    scope = service.view(requested)

    def report(status, answer=None, path=None, sources=None):
        elapsed = round((monotonic() - start) * 1000)
        if scope.snapshot() != scope.members:
            return dict(
                status="insufficient", answer=None, path=[], sources=[], keyword_ranks={}, elapsed_ms=elapsed
            )
        return dict(
            status=status,
            answer=answer,
            path=path or [],
            sources=sources or [],
            keyword_ranks=ranks,
            elapsed_ms=elapsed,
        )

    match = re.fullmatch(r"展览 ([A-Za-z][A-Za-z0-9]+) 所在的园区是什么？", question)
    if not match or not scope.members:
        return report("insufficient")
    term = match[1]
    live = {}
    try:
        for lid in scope.members:
            if not scope.allows(lid):
                return report("insufficient")
            locator = service.approved_locator(scope, lid)
            if not isinstance(locator, Locator) or locator.library != lid:
                return report("insufficient")
            ref = locator.reference()
            response = request(f"/v1/libraries/{lid}/search", {"query": term})
            if response.get("engine") != "qmd" or not isinstance(response.get("hits"), list):
                return report("request-failed")
            ranks[lid] = [
                hit["original_rank"] for hit in response["hits"] if ref in hit.get("source_refs", [])
            ]
            if not scope.allows(lid):
                return report("insufficient")
            resolved = _resolve(request, locator)
            if resolved is None:
                return report("insufficient")
            live[lid] = resolved
        if scope.snapshot() != scope.members:
            return report("insufficient")
        # Loading the graph runtime for a membership or keyword read needlessly
        # initializes the numerical stack in every short-lived client.
        from light import build
        from network import trace_venue, venue_graph

        nodes, edges, refs = venue_graph(scope, live)
        if term not in nodes or len(edges) < 2:
            return report("insufficient")
        with tempfile.TemporaryDirectory() as tmp:
            graph = await build(tmp, "venues", nodes, edges)
            try:

                async def search(name):
                    return await graph.get_knowledge_graph(name, max_depth=2)

                answer = await trace_venue(term + "所在的园区是什么？", search, scope, live, refs)
            finally:
                await graph.finalize_storages()
        sources = answer["sources"]
        if len(sources) != 2 or len({s["library_id"] for s in sources}) != 2:
            return report("insufficient")
        for ref in sources:
            lid = ref["library_id"]
            if not scope.allows(lid) or _resolve(request, live[lid].locator) != live[lid]:
                return report("insufficient")
        return report("verified", answer["answer"], answer["path"], sources)
    except OSError:
        return report("service-unreachable")
    except QueryError as exc:
        return report(exc.kind)
    except (KeyError, ValueError, TypeError, AttributeError):
        return report("invalid-evidence")
