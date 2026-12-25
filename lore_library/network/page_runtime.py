"""The network runtime the knowledge-network pages and HTTP API share (issue #359, #503)."""

import os
from dataclasses import dataclass

from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkService

NETWORK_DATABASE_VARIABLE = "LORE_LIBRARY_NETWORK_DATABASE_URL"


@dataclass(frozen=True)
class NetworkRuntime:
    """What the pages and the API read and write: the source map and, when LightRAG is
    configured, the index."""

    service: NetworkService
    index: NetworkIndexService | None
    lightrag_error: str | None = None


def network_runtime(request):
    """The network services of this app: the one a test put on the state, else the environment's."""
    state = request.app.state
    runtime = getattr(state, "network", None)
    if runtime is not None:
        return runtime
    conninfo = os.environ.get(NETWORK_DATABASE_VARIABLE, "").strip()
    if not conninfo:
        return None
    from lore_library.network.lightrag import LightRAGClient, LightRAGError

    service = NetworkService(conninfo, state.libraries)
    index = None
    error = None
    try:
        client = LightRAGClient.from_env()
    except LightRAGError as failure:
        error = str(failure)
    else:
        index = NetworkIndexService(conninfo, state.libraries, client)
    runtime = NetworkRuntime(service, index, error)
    state.network = runtime
    return runtime
