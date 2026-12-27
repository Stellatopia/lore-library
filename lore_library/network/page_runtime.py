"""The network services the knowledge-network pages use (issue #359)."""

import os
from dataclasses import dataclass

from starlette.background import BackgroundTask

from lore_library.network.lightrag import LightRAGClient, LightRAGError
from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkError, NetworkService


@dataclass(frozen=True)
class NetworkRuntime:
    """What the pages read and write: the source map and, when LightRAG is configured, the index."""

    service: NetworkService
    index: NetworkIndexService | None
    lightrag_error: str | None = None

    def selection_task(self, selection):
        if not selection["first"] or self.index is None:
            return None
        approved = [mapping for mapping in selection["added"] if mapping["status"] == "approved"]
        return BackgroundTask(self.index.update_selected, approved) if approved else None

    def update_activated(self, result):
        if self.index is not None:
            self.index.update_activated(result)

    def retry_update(self, network_id, library_id, source_id, version):
        rows = self.service.voted_mappings(
            network_id, library_id=library_id, source_id=source_id, include_selected=True
        )
        if not rows or not rows[0]["released"] or rows[0]["version"] != version:
            raise NetworkError("source-not-approved", source_id)
        status = self.index.status(network_id)
        if self.update_states(rows, status)[(library_id, source_id)] != "indexed":
            self.index.index_source(network_id, library_id, source_id, rows[0])
        self.index.index_derived(network_id, library_id, source_id, rows[0])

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
            elif doc.get("cleanup_error"):
                state = "failed"
            elif doc["status"] == "processed" and status["state"] == "ready":
                state = "indexed"
            elif doc["status"] == "failed" or doc["error"]:
                state = "failed"
            else:
                state = "processing"
            states[key] = state
        return states


NETWORK_DATABASE_VARIABLE = "LORE_LIBRARY_NETWORK_DATABASE_URL"


def network_runtime(request):
    """The network services of this app: the one a test put on the state, else the environment's."""
    state = request.app.state
    runtime = getattr(state, "network", None)
    if runtime is not None:
        return runtime
    conninfo = os.environ.get(NETWORK_DATABASE_VARIABLE, "").strip()
    if not conninfo:
        return None
    # One bound service: the publisher's release sync lives on the index service's own
    # NetworkService, so the runtime reuses that instance when an index is configured and
    # publication reaches the per-network sync (issue #544 rework).
    index = None
    error = None
    try:
        client = LightRAGClient.from_env()
    except LightRAGError as failure:
        error = str(failure)
    else:
        index = NetworkIndexService(conninfo, state.libraries, client, state.runtime_dir)
        runtime = NetworkRuntime(index.network, index, error)
        state.network = runtime
        return runtime
    runtime = NetworkRuntime(NetworkService(conninfo, state.libraries, state.runtime_dir), None, error)
    state.network = runtime
    return runtime
