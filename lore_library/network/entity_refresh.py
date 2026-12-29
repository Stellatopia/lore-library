"""Read the isolated #527 graph against current evidence. Never publish or infer a decision."""

from lore_library.network.comparable_facts import compare_facts
from lore_library.network.entity_decision import _verified
from lore_library.network.entity_decisions_store import _snapshot
from lore_library.network.entity_graph import _collect, _key, _project
from lore_library.network.rebuild import network_uuid


def _match(hit, hits):
    if not isinstance(hit, dict):
        return None
    try:
        key = _key(hit)
    except (KeyError, TypeError):
        return None
    if key in hits and _verified(hit, [hits[key]]):
        return key
    return None


def _pair(left, right, hits):
    a, b = _match(left, hits), _match(right, hits)
    if a and b and a != b:
        return frozenset((a, b))
    return None


def _current(index, conn, snapshot, graph, generation):
    """An exact occurrence must exist on both sides of the read. Never substitute by name."""
    network = str(snapshot.network)
    build = conn.execute(
        "SELECT 1 FROM public.network_index_build "
        "WHERE network_id=%s AND generation=%s AND status='succeeded'",
        (snapshot.network, generation),
    ).fetchone()
    if not build:
        return {}, [], set(), set()
    members = {}
    names, sources = {}, {}
    links, decided = set(), set()
    for node in graph["nodes"]:
        props = node["properties"]
        present = set()
        for member in props.get("mentions", []):
            hit = member.get("mention")
            if not isinstance(hit, dict) or hit.get("network_id") != network:
                continue
            name = hit.get("name")
            if not isinstance(name, str) or not name.strip() or "\n" in name or len(name) > 200:
                continue
            if not all(isinstance(hit.get(k), str) for k in ("library_id", "source_id")):
                continue
            key = member.get("key")
            admission = member.get("admission")
            history = member.get("decided_with")
            if not isinstance(key, str) or not admission or not isinstance(history, list):
                continue
            decided.update(
                frozenset((key, other)) for other in history if isinstance(other, str) and other != key
            )
            members[key] = hit
            present.add(key)
            names[name] = None
            sources[hit["library_id"], hit["source_id"]] = admission
        for link in props.get("links", []):
            pair = frozenset((link.get("left"), link.get("right")))
            if len(pair) == 2 and pair <= present:
                links.add(pair)

    if not members:
        return {}, [], set(), set()

    # The article revision counts commits to the entire library. A change to another file
    # must not hide an unchanged, independently verified relation.
    previous = {}
    for edge in graph["edges"]:
        old = edge["properties"]
        subject = old.get("subject", {}).get("mention")
        if not _match(subject, members):
            continue
        for source_id, stamp in old.get("article_sources", {}).items():
            sources.setdefault((subject["library_id"], source_id), stamp)
        previous.setdefault((old.get("article_sha256"), old.get("position")), []).append(old)
    _, _, current, relations = _collect(index, conn, snapshot, names, sources=sources)
    hits = {key: current[key] for key, hit in members.items() if _match(hit, current) == key}
    kept = []
    for row in relations:
        if not _pair(row["subject"]["mention"], row["object"]["mention"], hits):
            continue
        candidates = previous.get((row["article_sha256"], row["position"]), ())
        # Older projections omitted optional fields. Recover them only from the
        # verified article at the same digest and position, never from cached values.
        if any(_matches_relation(old, row) for old in candidates):
            kept.append(row)
    return hits, kept, links, decided | links


def _matches_relation(old, row):
    expected = {**old, "article_version": row["article_version"]}
    for key in ("qualifiers", "value", "unit", "note"):
        if key in row:
            expected.setdefault(key, row[key])
    return expected == row


def _decisions(store, network, hits, links):
    """Re-derive aliases from valid pairs only, including decisions that kept nodes separate."""
    scopes = {(h["library_id"], h["source_id"], h["version"]) for h in hits.values()}
    decisions, verdicts = {}, {}
    for scope in sorted(scopes):
        for row in store.affected(network, *scope):
            pair = _pair(row["left"]["mention"], row["right"]["mention"], hits)
            if pair:
                verdicts.setdefault(pair, set()).add(row["decision"])
                decisions[pair] = {**row, "may_link": pair in links and row["may_link"]}
    for pair, states in verdicts.items():
        if len(states) > 1:
            decisions[pair].update(decision="pending", may_link=False)
    return decisions


def _status(pair, decisions, decided, live):
    if pair in live:
        state = "same"
    elif pair in decisions:
        state = decisions[pair]["decision"]
        if state not in ("different", "pending"):
            state = "invalid"
    elif pair is None or pair in decided:
        state = "invalid"
    else:
        state = "unjudged"
    return {"decision": state, "may_link": state == "same", "may_infer": state == "unjudged"}


def read_entity_graph(index, network_id, graph, store, *, generation, pairs=()):
    """Supply the result's original generation, including for cached reads. Statuses follow pair order."""
    network = network_uuid(network_id)
    with _snapshot(index, network) as (conn, snapshot):
        hits, relations, links, decided = _current(index, conn, snapshot, graph, generation)
        decisions = _decisions(store, str(network), hits, links)
        nodes, edges = _project(hits, relations, decisions.values(), snapshot.admissions, decided)
        live = {
            frozenset((link["left"], link["right"])) for node in nodes for link in node["properties"]["links"]
        }
        targets = (
            (row["left"]["mention"], row["right"]["mention"], row["decision"]) for row in decisions.values()
        )
        facts = compare_facts(str(network), edges, target_decisions=targets)
        return {
            "facts": [{**fact, "generation": generation} for fact in facts],
            "nodes": nodes,
            "edges": edges,
            "truncated": graph["truncated"],
            "decisions": [_status(_pair(a, b, hits), decisions, decided, live) for a, b in pairs],
        }
