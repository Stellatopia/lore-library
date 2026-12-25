"""The network services the knowledge-network pages use (issue #359)."""

from dataclasses import dataclass

from lore_library.network.rebuild import NetworkIndexService
from lore_library.network.service import NetworkService


@dataclass(frozen=True)
class NetworkRuntime:
    """What the pages read and write: the source map and, when LightRAG is configured, the index."""

    service: NetworkService
    index: NetworkIndexService | None
    lightrag_error: str | None = None
