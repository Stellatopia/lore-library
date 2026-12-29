"""Bind extraction to verified Wiki roles. Recompute the proof on reads, never persist an alias map."""

from hashlib import sha256

from lore_library.citations import split_lines
from lore_library.knowledge.llm import HttpModel, ModelError
from lore_library.network.entity_candidates import network_candidates
from lore_library.network.entity_decisions_store import EntityDecisionStore, _approved_source, _snapshot
from lore_library.network.entity_graph import _decisions, _key, _project
from lore_library.network.entity_refresh import _match, _pair, _status, read_entity_graph
from lore_library.network.graph import CHUNK_MARK, _pieces
from lore_library.network.rebuild import network_uuid
from lore_library.network.record_binding import BOUND, digest, prefix
from lore_library.network.service import NetworkError


def plans(index, network, items, relations, mappings, heads, day, skipped, *, register):
    hits = {}
    for row in relations:
        ends = [row[role]["mention"] for role in ("subject", "object")]
        hits.update((_key(hit), hit) for hit in ends if hit)
        if not all(ends):
            skipped.append(
                {"path": row["article"], "position": row["position"], "reason": "unlocated_endpoint"}
            )
    store = EntityDecisionStore(index)
    libraries = sorted({hit["library_id"] for hit in hits.values()})
    with _snapshot(index, network_uuid(network)) as (conn, snapshot):
        snapshot.heads.update(heads)
        if day != snapshot.day:
            raise NetworkError("version-changed", "source validity day changed")
        for mapping in mappings.values():
            approved = _approved_source(index, conn, snapshot, mapping)
            if not approved or approved[1] != mapping:
                raise NetworkError("version-changed", "source admission changed")
        rows = store.review(network, libraries)
        if rows is None:
            raise NetworkError("index-paused", "entity decisions unavailable")
        if register:
            candidates = network_candidates(network, hits.values(), relations=relations)
            if candidates.truncated:
                skipped.append({"reason": "candidate_limit"})
            if candidates.evidence:
                try:
                    model = index.model if index.model is not None else HttpModel.from_env()
                except ModelError:
                    model = None
                list(_decisions(index, network, store, model, hits, candidates.pairs, candidates.ambiguous))
                rows = store.review(network, libraries)
        decisions = {}
        for row in rows:
            pair = _pair(row["left"]["mention"], row["right"]["mention"], hits)
            if pair:
                decisions[pair] = row
        for row in relations:
            lib = row["evidence"][0]["library_id"]
            row["article_sources"] = {
                source: snapshot.admissions[lib, source] for source in row["article_sources"]
            }
        nodes, _ = _project(hits, (), decisions.values(), snapshot.admissions)
        live = {
            frozenset((link["left"], link["right"])) for node in nodes for link in node["properties"]["links"]
        }
        decisions = [{**row, **_status(pair, decisions, decisions, live)} for pair, row in decisions.items()]
        return _documents(items, relations, nodes, decisions, snapshot.admissions)


def _documents(items, relations, nodes, decisions, admissions):
    # The engine key changes on either removal, even when the former minimum would survive.
    identities = {}
    for node in nodes:
        proof = node["properties"]
        members = {m["key"]: m["admission"] for m in proof["mentions"]}
        proof["decisions"] = [
            row
            for row in decisions
            if any(_key(row[side]["mention"]) in members for side in ("left", "right"))
        ]
        for key in members:
            identities[key] = (digest(members), proof)

    documents = {
        item.item_key: {
            "text": digest(item.text),
            "admission": admissions.get((item.library_id, item.source_id)),
            "records": [],
        }
        for item in items
    }
    raw = {(i.library_id, i.source_id): i for i in items if i.kind == "raw"}
    for row in relations:
        # A library revision advances for unrelated files. Bind the article itself by SHA.
        row.pop("article_version", None)
        ends = [row[role]["mention"] for role in ("subject", "object")]
        sides = []
        for role, hit in zip(("subject", "object"), ends, strict=True):
            if not hit:
                continue
            item = raw[hit["library_id"], hit["source_id"]]
            key, proof = identities[_key(hit)]
            quotes = [
                e["quote"]
                for e in row["evidence"]
                if e["citation"] in row[role]["citations"]
                and e["source_id"] == hit["source_id"]
                and item.text.find(e["quote"]) == item.text.rfind(e["quote"]) >= 0
            ]
            sides.append((item, key, quotes))
            allowed = list(quotes)
            if item.text.find(hit["name"]) == item.text.rfind(hit["name"]) >= 0:
                allowed.append(hit["name"])
            documents[item.item_key]["records"].append(
                {"names": [hit["name"]], "keys": [key], "quotes": allowed, "proof": proof}
            )
        if len(sides) != 2 or sides[0][0] != sides[1][0]:
            continue
        (item, a, left), (_, b, right) = sides
        if a != b and set(left).intersection(right):
            row["endpoints"] = [identities[_key(hit)][1] for hit in ends]
            documents[item.item_key]["records"].append(
                {
                    "names": [hit["name"] for hit in ends],
                    "keys": [a, b],
                    "quotes": sorted(set(left).intersection(right)),
                    "proof": row,
                }
            )
    return documents


def current(index, network, build_id, documents):
    """A changed verdict immediately retires affected graph records, even before the next rebuild."""
    return current_materials(index, network, build_id, documents)[0]


def current_materials(index, network, build_id, documents):
    """Recollect approved originals and every Wiki dependency independently of graph decisions."""
    return _materials(index, network, build_id, documents)[:2]


def _materials(index, network, build_id, documents, *, strict=False):
    if not any(BOUND.fullmatch(doc.get("file_source", "")) for doc in documents):
        return None, None, True, False, []
    items, skipped, expected = index._collect(network, bind=True, register=False)
    originals = {item.item_key: item for item in items if item.kind == "raw"}
    by_key = {item.item_key: item for item in items} if strict else {}
    status = index.status(network)
    if status["state"] != "ready" or status["latest_build"]["build_id"] != build_id:
        raise NetworkError("index-paused", "generation changed during read")
    remote = {
        doc["file_source"]: doc["document_id"]
        for doc in status["documents"]
        if doc["status"] == "processed" and doc["deleted_at"] is None
    }
    verified, admitted = {}, set()
    for doc in documents:
        key, name = doc["item_key"], doc["file_source"]
        if name not in remote or key not in expected:
            continue
        if strict:
            item = by_key[key]
            if (
                not BOUND.fullmatch(name)
                or (item.kind, item.library_id, item.source_id, item.path)
                != (doc["kind"], doc["library_id"], doc["source_id"], doc["path"])
                or sha256(item.text.encode()).hexdigest() != doc["content_sha256"]
            ):
                continue
        if name.startswith(prefix(network, key, expected[key]) + "-g"):
            admitted.add(name)
            verified[name] = {
                "document_id": remote[name],
                "records": expected[key]["records"],
                "source": (doc["library_id"], doc["source_id"]),
            }
        elif key in originals:
            # A verdict change retires the graph fingerprint, not an unchanged approved raw body.
            item = originals[key]
            if (item.library_id, item.source_id, item.path) == (
                doc["library_id"],
                doc["source_id"],
                doc["path"],
            ) and sha256(item.text.encode()).hexdigest() == doc["content_sha256"]:
                admitted.add(name)
    incomplete = bool(skipped) or len(verified) != len(documents) or len(verified) != len(expected)
    truncated = any(row.get("reason") == "candidate_limit" for row in skipped)
    locations = (
        _locations(index, network, documents, admitted, verified, expected, originals) if strict else []
    )
    return verified, admitted, incomplete, truncated, locations


def _locations(index, network, documents, admitted, verified, expected, originals):
    """Use freshly checked citations even when the old identity fingerprint no longer matches."""
    wiki = {
        (d["library_id"], d["path"])
        for d in documents
        if d["kind"] == "wiki" and d["file_source"] in verified
    }
    locations = []
    for doc in documents:
        if doc["kind"] != "raw" or doc["file_source"] not in admitted:
            continue
        item = originals[doc["item_key"]]
        library = index.libraries.get(item.library_id)
        version = library.source_versions().get(item.path)
        lines = split_lines(item.text)
        for record in expected[item.item_key]["records"]:
            proof = record["proof"]
            if (item.library_id, proof.get("article")) not in wiki:
                continue
            for cite in proof["evidence"]:
                if cite["network_id"] != network or cite["version"] != version:
                    continue
                if any(cite[k] != doc[k] for k in ("library_id", "source_id", "path", "content_sha256")):
                    continue
                start, end, quote = cite["start_line"], cite["end_line"], cite["quote"]
                if not (
                    1 <= start <= end <= len(lines) and quote and quote in "\n".join(lines[start - 1 : end])
                ):
                    continue
                location = {k: v for k, v in cite.items() if k not in ("network_id", "citation")}
                if location not in locations:
                    locations.append(location)
    return locations


def resolve(verified, sources, properties, *keys):
    """Require every original, both endpoints and a literal. Crab stores undirected edges."""
    proofs = []
    text = properties.get("description")
    if not isinstance(text, str) or not text:
        return None
    identifiers = _pieces(properties.get("source_id"), split_on_space=True)
    if not identifiers or {value.rsplit(CHUNK_MARK, 1)[0] for value in identifiers} != {
        verified.get(name, {}).get("document_id") for name in sources
    }:
        return None
    descriptions = set(text.split("<SEP>"))
    matched = set()
    for source in sources:
        records = [
            r
            for r in verified.get(source, {}).get("records", [])
            if tuple(r["keys"]) in (keys, keys[::-1]) and descriptions.intersection(r["quotes"])
        ]
        if not records:
            return None
        for record in records:
            matched.update(record["quotes"])
            if record["proof"] not in proofs:
                proofs.append(record["proof"])
    if not proofs or not descriptions <= matched:
        return None
    if len(keys) == 1:
        expected = {(m["mention"]["library_id"], m["mention"]["source_id"]) for m in proofs[0]["mentions"]}
        actual = {tuple(verified[name]["source"]) for name in sources}
        if expected != actual:
            return None
    return {"keys": list(keys), "evidence": proofs}


def entry_binding(verified, sources, section, entry):
    keys = (
        (entry.get("entity_name"),) if section == "entities" else (entry.get("src_id"), entry.get("tgt_id"))
    )
    return resolve(verified, sources, entry, *keys)


def _published(index, network, build_id, generation):
    status = index.status(network)
    build = status["latest_build"] or {}
    docs = status["documents"]
    identity = (network, build_id, generation)
    if (
        not build_id
        or type(generation) is not int
        or generation < 1
        or status["state"] != "ready"
        or status["network_id"] != network
        or status["generation"] != generation
        or build.get("status") != "succeeded"
        or build.get("documents_total") != len(docs)
        or build.get("documents_succeeded") != len(docs)
        or build.get("documents_failed") != 0
        or any((row["network_id"], row["build_id"], row["generation"]) != identity for row in [build, *docs])
        or any(
            d["status"] != "processed" or d["deleted_at"] is not None or not d["document_id"] for d in docs
        )
        or any(
            len({d[field] for d in docs}) != len(docs) for field in ("item_key", "file_source", "document_id")
        )
    ):
        raise NetworkError("index-paused", "current build unavailable")
    return status


def _matches_endpoint(props, key, hit, doc):
    members = props.get("mentions", [])
    hits = {m["key"]: m["mention"] for m in members}
    return (
        hit is not None
        and (hit["library_id"], hit["source_id"]) == (doc["library_id"], doc["source_id"])
        and _match(hit, hits) is not None
        and digest({m["key"]: m["admission"] for m in members}) == key
    )


def _bound_proofs(docs, verified):
    """Pass only the original directional proofs and their published endpoint memberships."""
    nodes, edges = {}, []
    missing = False
    wiki = {
        (d["library_id"], d["path"]) for d in docs if d["kind"] == "wiki" and d["file_source"] in verified
    }
    for doc in docs:
        records = verified.get(doc["file_source"], {}).get("records", [])
        mentions = {r["keys"][0] for r in records if len(r["keys"]) == 1}
        covered = set()
        for record in records:
            keys = record["keys"]
            if len(keys) != 2:
                continue
            proof = record["proof"]
            endpoints = proof.get("endpoints", [])
            if (
                len(endpoints) != 2
                or not record["quotes"]
                or (doc["library_id"], proof["article"]) not in wiki
                or not set(keys) <= mentions
                or not all(
                    _matches_endpoint(props, key, proof[role]["mention"], doc)
                    for role, key, props in zip(("subject", "object"), keys, endpoints, strict=True)
                )
            ):
                missing = True
                continue
            for key, props in zip(keys, endpoints, strict=True):
                nodes[key] = {"properties": props}
            covered.update(keys)
            edges.append({"properties": {k: v for k, v in proof.items() if k != "endpoints"}})
        missing |= bool(mentions - covered)
    return list(nodes.values()), edges, missing


def read_bound_graph(index, network, build_id, generation, store):
    """Read all current bindings, even when retrieval hit only one side of a comparison."""
    network = str(network_uuid(network))
    status = _published(index, network, build_id, generation)
    docs = status["documents"]
    materials = _materials(index, network, build_id, docs, strict=True)
    verified, _, incomplete, truncated, locations = materials
    nodes, edges, missing = _bound_proofs(docs, verified or {})
    skipped = status["latest_build"]["skipped"]
    truncated |= any(row.get("reason") == "candidate_limit" for row in skipped)
    graph = {"nodes": nodes, "edges": edges, "truncated": truncated}
    result = read_entity_graph(index, network, graph, store, generation=generation)
    if materials != _materials(index, network, build_id, docs, strict=True) or status != _published(
        index, network, build_id, generation
    ):
        raise NetworkError("index-paused", "bindings changed during read")
    return {
        **result,
        "locations": locations,
        "network_id": network,
        "build_id": build_id,
        "generation": generation,
        "incomplete": incomplete or missing or bool(skipped) or len(result["edges"]) != len(edges),
    }
