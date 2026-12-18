"""Offline LightRAG graph store. Curated facts, deterministic embeddings, no generative calls."""

import hashlib

import numpy as np
from lightrag import LightRAG
from lightrag.utils import EmbeddingFunc, Tokenizer


class Characters:
    def encode(self, text):
        return list(text.encode())

    def decode(self, ids):
        return bytes(ids).decode(errors="replace")


async def embed(texts, **kwargs):
    return np.array([list(hashlib.sha256(t.encode()).digest()) for t in texts], dtype=np.float32)


async def offline(*args, **kwargs):
    raise AssertionError("No external model enabled")


async def build(folder, name, sources, edges=()):
    rag = LightRAG(
        working_dir=folder,
        workspace=name,
        tokenizer=Tokenizer("local", Characters()),
        llm_model_func=offline,
        embedding_func=EmbeddingFunc(embedding_dim=32, max_token_size=2048, func=embed),
    )
    await rag.initialize_storages()
    chunks, entities, relations = [], [], []
    for entity, source in sources.items():
        path = source.library + "/" + source.filename
        info = dict(source_id=source.ref(1)["source_id"], file_path=path)
        chunks.append(dict(content=source.text, **info))
        entities.append(dict(entity_name=entity, entity_type="Place", description=source.text, **info))
    for left, label, right in edges:
        relations.append(
            dict(
                src_id=left,
                tgt_id=right,
                description=label,
                keywords=label,
                source_id=sources[left].ref(1)["source_id"],
                weight=1.0,
                file_path=sources[left].library + "/" + sources[left].filename,
            )
        )
    try:
        await rag.ainsert_custom_kg(dict(chunks=chunks, entities=entities, relationships=relations))
        return rag
    except Exception:
        await rag.finalize_storages()
        raise


async def ingest(folder, scope, libraries):
    """Validate each individual index before assembling a query-scoped network.

    ``libraries[key]`` holds one ``(entity, original)`` of the member ``key``, or a list of them
    when the library has several originals under one file name.
    """
    selected = {}
    for key in scope.snapshot():
        items = libraries[key]
        for entity, source in items if isinstance(items, list) else [items]:
            if key != source.library or entity in selected:
                raise ValueError("ambiguous owner or entity")
            rag = await build(folder, key, {entity: source})
            try:
                nodes = (await rag.get_knowledge_graph(entity)).nodes
                if len(nodes) != 1 or nodes[0].properties["description"] != source.text:
                    raise ValueError("unverified import")
                if scope.allows(key):
                    selected[entity] = source
            finally:
                await rag.finalize_storages()
    return {k: v for k, v in selected.items() if scope.allows(v.library)}
