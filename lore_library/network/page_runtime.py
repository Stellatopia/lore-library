"""The network services the knowledge-network pages use (issue #359)."""

import logging
from dataclasses import dataclass

import psycopg

from lore_library.library_disk import LibraryError
from lore_library.network.lightrag import LightRAGError
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import SNAPSHOT_FIELDS, NetworkError, NetworkService


@dataclass(frozen=True)
class NetworkRuntime:
    """What the pages read and write: the source map and, when LightRAG is configured, the index."""

    service: NetworkService
    index: NetworkIndexService | None
    lightrag_error: str | None = None

    def update_activated(self, result):
        """Dispatch once from the committed final vote; one failed target cannot cancel its peers."""
        if self.index is None:
            return
        voted = result["mapping"]
        for target in result["activated_network_ids"]:
            try:
                rows = self.service.voted_mappings(
                    target, library_id=voted["library_id"], source_id=voted["source_id"]
                )
                for mapping in rows:
                    if mapping["released"] and all(mapping[key] == voted[key] for key in SNAPSHOT_FIELDS):
                        self.index.index_source(target, mapping["library_id"], mapping["source_id"], mapping)
            except (LightRAGError, NetworkError, LibraryError, psycopg.Error):
                logging.getLogger(__name__).exception("Incremental update failed for network %s", target)

    def retry_update(self, network_id, library_id, source_id, version):
        rows = self.service.voted_mappings(network_id, library_id=library_id, source_id=source_id)
        if not rows or not rows[0]["released"] or rows[0]["version"] != version:
            raise NetworkError("source-not-approved", source_id)
        status = self.index.status(network_id)
        if self.update_states(rows, status)[(library_id, source_id)] != "indexed":
            self.index.index_source(network_id, library_id, source_id, rows[0])

    @staticmethod
    def update_states(votes, status):
        docs = {
            (doc["library_id"], doc["source_id"]): doc
            for doc in status["documents"]
            if doc["kind"] == "raw" and not doc["deleted_at"]
        }
        states = {}
        build = status["latest_build"]
        for mapping in votes:
            key = (mapping["library_id"], mapping["source_id"])
            doc = docs.get(key)
            if not mapping["released"]:
                state = "pending_votes"
            elif build and build["status"] == "failed":
                state = "failed"
            elif (
                not doc
                or doc["content_sha256"] != mapping["content_sha256"]
                or doc["path"] != mapping["path"]
            ):
                state = "waiting"
            elif doc["status"] == "processed" and status["state"] == "ready":
                state = "indexed"
            elif doc["status"] == "failed" or doc["error"]:
                state = "failed"
            else:
                state = "processing"
            states[key] = state
        return states
