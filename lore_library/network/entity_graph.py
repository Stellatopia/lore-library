"""Build input for isolated, occurrence-aware extraction. No whole-text engine integration."""

import json
from hashlib import sha256

from lore_library.network.entity_decision import MAX_PAIRS, _verified, decide_mentions
from lore_library.network.entity_decisions_store import _approved_source, _ref, _snapshot
from lore_library.network.entity_mentions import library_mentions
from lore_library.network.rebuild import network_uuid
from lore_library.network.service import NetworkError


def _key(hit):
    return sha256(json.dumps([hit["network_id"], _ref(hit)], sort_keys=True).encode()).hexdigest()


def _collect(index, conn, snapshot, names, *, sources=None):
    """Keep raw documents intact. Only verified, located Wiki relations supply graph edges."""
    documents, skipped, hits, relations = [], [], {}, {}
    for library_id, library, mappings in index._selected_libraries(str(snapshot.network)):
        live = []
        for mapping in mappings:
            source = library_id, mapping["source_id"]
            if sources is not None and source not in sources:
                continue
            approved = _approved_source(index, conn, snapshot, mapping)
            if approved and (sources is None or snapshot.admissions[source] == sources[source]):
                live.append(approved[1])
        if not live:
            continue
        items = []
        paths, _, articles = index._collect_library(
            library, library_id, live, items, skipped, as_of=snapshot.day
        )
        raw = {item.path: item.text for item in items if item.kind == "raw"}
        documents.extend(item for item in items if item.kind == "raw")
        revision = library.revision()
        for name in names:
            mentions, rows = library_mentions(name, paths, raw, articles, revision, snapshot.day)
            for hit in mentions:
                hits[_key(hit)] = hit
            for row in rows:
                left, right = row["subject"]["mention"], row["object"]["mention"]
                if left is None or right is None:
                    continue
                for hit in (left, right):
                    hits[_key(hit)] = hit
                # A verified article can also depend on originals without a graph mention.
                article = articles[row["article"]][0]
                support = {c.path for c in article.citations}
                support.update(p for p in article.frontmatter.get("sources") or [] if isinstance(p, str))
                row["article_sources"] = {
                    paths[p]["source_id"]: snapshot.admissions[library_id, paths[p]["source_id"]]
                    for p in support
                }
                relations[library_id, row["article"], row["position"]] = row
    return documents, skipped, hits, relations.values()


def _decisions(index, network, store, model, hits, pairs, ambiguous):
    requested, missing, disputed = {}, [], []
    for i, pair in enumerate([*pairs, *ambiguous]):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        a, b = [_verified(side, hits.values()) for side in pair]
        if not a or not b or a == b:
            continue
        key = frozenset((_key(a), _key(b)))
        if key in requested:
            continue
        if i < len(pairs) and a["name"].casefold() != b["name"].casefold():
            continue
        requested[key] = (a, b)
        if store.get(network, a, b) is None:
            (missing if i < len(pairs) else disputed).append((a, b))
    if missing or disputed:
        for result in decide_mentions(index, network, missing, model, ambiguous=disputed):
            store.register(network, result)

    # A concurrent user decision can win registration. Use only the effective, oriented pair.
    for a, b in requested.values():
        row = store.get(network, a, b)
        if row and _verified(row["left"]["mention"], [a]) and _verified(row["right"]["mention"], [b]):
            yield row


def _project(hits, relations, decisions, admissions, previous=()):
    # Record pair history separately from traversable links. A missing verdict is not a fresh candidate.
    decided = {key: set() for key in hits}
    for a, b in previous:
        if a in hits and b in hits:
            decided[a].add(b)
            decided[b].add(a)
    neighbors = {key: {key} for key in hits}
    aliases = {}
    links = []
    for row in sorted(decisions, key=lambda r: (r["source"] == "user", r["decision"] != "pending")):
        left, right = row["left"], row["right"]
        a, b = _key(left["mention"]), _key(right["mention"])
        decided[a].add(b)
        decided[b].add(a)
        aliases[a], aliases[b] = left["alias"], right["alias"]
        if row["decision"] == "same" and row["may_link"] and row["source"] in ("user", "model"):
            neighbors[a].add(b)
            neighbors[b].add(a)
            links.append((a, b, row["source"]))

    # Share a key only in a fully confirmed group. A-B and B-C cannot bypass a missing,
    # pending or different A-C, including when decisions came from different builds.
    ids = {
        key: min(group) if all(neighbors[other] == group for other in group) else key
        for key, group in neighbors.items()
    }
    nodes = {}
    for key, hit in hits.items():
        node = nodes.setdefault(ids[key], {"mentions": [], "links": []})
        node["mentions"].append(
            {
                "key": key,
                "alias": aliases.get(key, hit["name"]),
                "mention": hit,
                "admission": admissions[hit["library_id"], hit["source_id"]],
                "decided_with": sorted(decided[key]),
            }
        )
    for a, b, source in links:
        if ids[a] == ids[b]:
            nodes[ids[a]]["links"].append({"left": a, "right": b, "source": source})
    edges = []
    for row in relations:
        source = ids[_key(row["subject"]["mention"])]
        target = ids[_key(row["object"]["mention"])]
        edges.append({"source": source, "target": target, "properties": row})
    records = [
        {"id": key, "labels": list(dict.fromkeys(m["alias"] for m in node["mentions"])), "properties": node}
        for key, node in nodes.items()
    ]
    return records, edges


def collect_entity_graph(index, network_id, names, store, model, *, pairs=(), ambiguous=()):
    """Collect raw inputs and scoped graph records before the fixture groups nodes on each rebuild.

    Names and candidate pairs are supplied by the caller. Never discover pairs by comparing a library.
    """
    network = network_uuid(network_id)
    if len(pairs) + len(ambiguous) > MAX_PAIRS:
        raise NetworkError("invalid-input", "too many entity comparisons")
    if not isinstance(names, (list, tuple)) or not all(
        isinstance(n, str) and n.strip() and "\n" not in n and len(n) <= 200 for n in names
    ):
        raise NetworkError("invalid-input", "invalid entity name")
    with _snapshot(index, network) as (conn, snapshot):
        documents, skipped, hits, relations = _collect(index, conn, snapshot, dict.fromkeys(names))
        decisions = _decisions(index, str(network), store, model, hits, pairs, ambiguous)
        nodes, edges = _project(hits, relations, decisions, snapshot.admissions)
        return documents, skipped, nodes, edges
