"""Explicit relation steps and bounded shortest paths out of confirmed concepts (issues #421, #422).

A read-only lookup over the relations the caller has already verified. Each relation is shaped like
a ``concept-relation`` row of ``lore/relations.jsonl`` with the resolved identities the upstream
step supplies: ``subject_id`` and ``object_id`` are the two concept identifiers, ``library_id`` is
the owning library, and ``verb``, ``qualifiers`` and the relation's own ``evidence`` keep the
fields and meaning of ``files_relations``. An edge is only returned on its own evidence, meaning
at least one evidence entry carrying ``source_id``, ``path`` and an original line range
``start_line``-``end_line``; endpoint provenance, another relation's evidence, or a same-named
concept with a different identifier never fills an edge in.

``one_hop`` reads one explicit step; ``shortest_paths`` walks those same steps layer by layer under
a hop ceiling, an expansion budget and a result budget. Directions are preserved as the original
relation wrote them. ``path_inference`` marks an already chosen ordered path and each of its
prefixes with where the first model pairing entered the path (issue #520), without walking,
reading evidence anew or calling a model. This module reads no library, builds no persistent
index, merges no entities across libraries, recurses nowhere, and calls no HTTP endpoint, model
or page.
"""

from collections.abc import Iterable, Mapping

RELATION_TEXT_FIELDS = (
    "subject",
    "subject_type",
    "verb",
    "object",
    "object_type",
    "value",
    "unit",
    "note",
)
EDGE_IDENTITY_FIELDS = (
    "library_id",
    "subject_id",
    "subject",
    "subject_type",
    "verb",
    "object_id",
    "object",
    "object_type",
    "value",
    "unit",
    "note",
)
EVIDENCE_FIELDS = ("key", "quote", "source_status")


def one_hop(start_id, relations):
    """The distinct explicit steps whose subject is the already resolved node ``start_id``.

    ``relations`` are mappings with the resolved ``subject_id``, ``object_id`` and ``library_id``
    of one library; their identifiers are compared literally and never by display name, and the
    module never equates identifiers across libraries. A returned step keeps the original
    direction (``subject_id`` -> ``object_id``), the relation fields, its qualifiers, the owning
    library, and the deduplicated evidence entries the edge itself carries. Relations without at
    least one complete evidence entry are refused. Duplicate edges are returned once with their
    evidence merged by source location; edges that differ in any relation field or qualifier stay
    separate. The result is in input order, and an unknown node or malformed input gives ``[]``.
    """
    if not isinstance(start_id, str) or not start_id:
        return []
    if not isinstance(relations, Iterable) or isinstance(relations, (str, bytes, bytearray, Mapping)):
        return []
    steps = {}
    for relation in relations:
        step = _step(relation, start_id)
        if step is None:
            continue
        key = _edge_key(step)
        existing = steps.get(key)
        if existing is None:
            steps[key] = step
        else:
            existing["evidence"] = _join_evidence(existing["evidence"], step["evidence"])
    return list(steps.values())


def shortest_paths(start_ids, relations, *, max_hops, expansion_budget, result_budget):
    """Shortest explicit paths from the hit starts under hop and work budgets (issue #422).

    ``start_ids`` are the resolved identifiers of the hit concepts in preference order; duplicates
    are folded. ``relations`` are the resolved relation mappings ``one_hop`` accepts. ``max_hops``
    is the validated non-negative hop ceiling (its service upper bound is checked by the caller).
    ``expansion_budget`` bounds the outgoing candidate relations actually checked while expanding
    nodes; ``result_budget`` bounds the returned path entries. A negative or non-integer budget or
    hop ceiling, or an invalid start list, raises ``ValueError``.

    Paths are found layer by layer from all starts together, so a target reached by any start in
    the fewest hops is kept once. Ties keep the first discovery in stable order: starts in input
    order, then relations in input order. A 0-hop entry is the start itself with an empty path and
    expands nothing. Each path edge keeps the direction, relation fields, qualifiers and merged
    deduplicated evidence of ``one_hop``. Cycles, repeated edges and repeated starts terminate.

    ``relations`` is read once up front to group raw candidates by literal ``subject_id`` (an
    in-memory O(E) input scan reading only that field, not counted in ``checked_candidates``).
    Expansion then streams one outgoing candidate at a time, validating it with ``one_hop`` and
    writing any new target before looking at the next candidate, so no path list is collected
    before slicing. ``checked_candidates`` counts exactly those candidate validations. Exhausting
    ``expansion_budget`` stops before validating another candidate; a new target when
    ``result_budget`` is already full stops with ``result_budget`` before checking further
    candidates. Filling the result budget exactly is only truncated when a further new target or
    unexhausted candidate work proves it; the first cause is kept in ``truncated_by``.

    The result is ``{"paths", "checked_candidates", "truncated", "truncated_by"}``: ``paths``
    entries are ``{"start_id", "target_id", "hops", "path"}`` where ``path`` is the ordered edge
    sequence from ``start_id`` to ``target_id``. If either budget stops the search before it
    finishes, ``truncated`` is true and ``truncated_by`` names the first exhausted budget
    (``"expansion_budget"`` or ``"result_budget"``); otherwise they are false and ``None``.
    """
    starts = _start_ids(start_ids)
    _limit(max_hops, "max_hops")
    _limit(expansion_budget, "expansion_budget")
    _limit(result_budget, "result_budget")
    result = {"paths": [], "checked_candidates": 0, "truncated": False, "truncated_by": None}
    paths = result["paths"]
    seen = set()
    chosen = {}
    frontier = []
    for start_id in starts:
        if len(paths) >= result_budget:
            _cut(result, "result_budget")
            return result
        seen.add(start_id)
        paths.append({"start_id": start_id, "target_id": start_id, "hops": 0, "path": []})
        frontier.append((start_id, start_id, []))
    if max_hops == 0 or not frontier:
        return result
    grouped = _by_subject(relations) if _is_iterable(relations) else {}
    depth = 0
    while frontier and depth < max_hops:
        next_frontier = []
        for node_id, start_id, parent_path in frontier:
            for relation in grouped.get(node_id, ()):
                if result["checked_candidates"] >= expansion_budget:
                    _cut(result, "expansion_budget")
                    return result
                result["checked_candidates"] += 1
                found = one_hop(node_id, [relation])
                if not found:
                    continue
                step = found[0]
                target_id = step["object_id"]
                if target_id in seen:
                    _merge_step(chosen.get(target_id), step)
                    continue
                if len(paths) >= result_budget:
                    _cut(result, "result_budget")
                    return result
                seen.add(target_id)
                path = parent_path + [step]
                paths.append({"start_id": start_id, "target_id": target_id, "hops": depth + 1, "path": path})
                chosen[target_id] = step
                if depth + 1 < max_hops:
                    next_frontier.append((target_id, start_id, path))
        frontier = next_frontier
        depth += 1
    return result


def path_inference(path, judgements):
    """Mark each retained prefix of one chosen path with its first model-paired hop (issue #520).

    ``path`` is one already selected ordered edge sequence, each edge shaped like a step of
    ``one_hop``. ``judgements`` holds the per-edge determinations, aligned by position with
    ``path``. A determination is a mapping whose ``inferred_here`` (or ``inferred`` / ``paired``)
    says that entering that edge depended on a model pairing; when true it must carry a non-empty
    pairing basis under ``basis`` (or ``pairing_basis`` / ``pairing`` / ``evidence``). A plain
    boolean is accepted as the inference flag and then has no basis.

    A direct hit is hop 0. Each edge with its own provenance advances the hop number by one; an
    entry that is not such a relation, such as a word-sense display, adds no hop and is never
    marked as an inference step or as a continuation of one. Every retained prefix is returned as
    ``{"hop", "inferred_here", "first_inferred_hop"}`` in path order: ``inferred_here`` is true
    only on an edge that itself relied on a model pairing, ``first_inferred_hop`` is the earliest
    such hop up to and including that prefix or ``None`` when there is none, and later prefixes
    keep that value while a further inference marks that edge again.

    An inferred edge without a pairing basis is not returned as an explicit fact: the path is
    truncated before it and only the marks of the retained prefixes are returned, so a missing or
    malformed judgement truncates the same way. Each call reads only its own path and judgements.
    """
    steps = _path_entries(path)
    decisions = _path_entries(judgements)
    marks = []
    first_inferred = None
    hop = 0
    for index, entry in enumerate(steps):
        if index >= len(decisions):
            break
        if _provenance_step(entry) is None:
            marks.append({"hop": hop, "inferred_here": False, "first_inferred_hop": first_inferred})
            continue
        inferred, basis = _inference_judgement(decisions[index])
        if inferred is None:
            break
        if inferred and basis is None:
            break
        hop += 1
        if inferred and first_inferred is None:
            first_inferred = hop
        marks.append({"hop": hop, "inferred_here": inferred, "first_inferred_hop": first_inferred})
    return marks


def _path_entries(value):
    """The entries of an ordered path or judgement sequence, or ``[]`` when not one."""
    if not _is_iterable(value):
        return []
    return list(value)


def _provenance_step(entry):
    """The normalized relation step when ``entry`` is a relation with its own provenance."""
    if not isinstance(entry, Mapping):
        return None
    return _step(entry, entry.get("subject_id"))


def _inference_judgement(judgement):
    """The inference flag and pairing basis, or ``(None, None)`` when the judgement is unreadable."""
    if isinstance(judgement, bool):
        return judgement, None
    if not isinstance(judgement, Mapping):
        return None, None
    inferred = False
    for name in ("inferred_here", "inferred", "paired"):
        value = judgement.get(name)
        if value is None:
            continue
        if not isinstance(value, bool):
            return None, None
        inferred = value
        break
    if not inferred:
        return False, None
    for name in ("basis", "pairing_basis", "pairing", "evidence"):
        value = judgement.get(name)
        if _has_basis(value):
            return True, value
    return True, None


def _has_basis(value):
    if isinstance(value, str):
        return bool(value)
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (list, tuple)):
        return any(_has_basis(item) for item in value)
    return value is not None and value is not False


def _start_ids(start_ids):
    """The distinct, non-empty start identifiers in input order, or ``ValueError``."""
    if not _is_iterable(start_ids):
        raise ValueError("start_ids must be an iterable of non-empty identifiers")
    starts, seen = [], set()
    for start_id in start_ids:
        if not _text(start_id):
            raise ValueError("start_ids must contain non-empty identifiers")
        if start_id not in seen:
            seen.add(start_id)
            starts.append(start_id)
    return starts


def _limit(value, name):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative whole number")


def _cut(result, cause):
    if not result["truncated"]:
        result["truncated"] = True
        result["truncated_by"] = cause


def _is_iterable(value):
    return isinstance(value, Iterable) and not isinstance(value, (str, bytes, bytearray, Mapping))


def _by_subject(relations):
    """Raw candidate relations grouped by their literal subject identifier, in input order."""
    grouped = {}
    for relation in relations:
        if not isinstance(relation, Mapping):
            continue
        subject_id = relation.get("subject_id")
        if _text(subject_id):
            grouped.setdefault(subject_id, []).append(relation)
    return grouped


def _merge_step(existing, step):
    """Merge duplicate-edge evidence into the already chosen edge, if it is the same edge."""
    if existing is not None and _edge_key(existing) == _edge_key(step):
        existing["evidence"] = _join_evidence(existing["evidence"], step["evidence"])


def _step(relation, start_id):
    """One normalized step of ``relation`` when its subject is ``start_id`` and it has own evidence."""
    if not isinstance(relation, Mapping):
        return None
    subject_id = relation.get("subject_id")
    object_id = relation.get("object_id")
    library_id = relation.get("library_id")
    verb = relation.get("verb")
    if subject_id != start_id:
        return None
    if not all(_text(value) for value in (object_id, library_id, verb)):
        return None
    step = {
        "library_id": library_id,
        "subject_id": subject_id,
        "object_id": object_id,
        "verb": verb,
    }
    for field in RELATION_TEXT_FIELDS:
        value = relation.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            return None
        if value:
            step[field] = value
    qualifiers = relation.get("qualifiers")
    if qualifiers is not None:
        if not isinstance(qualifiers, Mapping) or any(
            not isinstance(name, str) or not isinstance(text, str) for name, text in qualifiers.items()
        ):
            return None
        if qualifiers:
            step["qualifiers"] = dict(qualifiers)
    evidence = _evidence(relation.get("evidence"))
    if not evidence:
        return None
    step["evidence"] = evidence
    return step


def _evidence(entries):
    """The distinct, complete evidence entries of one relation, in input order."""
    if not isinstance(entries, list):
        return []
    result, seen = [], set()
    for entry in entries:
        clean = _evidence_entry(entry)
        if clean is None:
            continue
        key = _evidence_key(clean)
        if key in seen:
            continue
        seen.add(key)
        result.append(clean)
    return result


def _evidence_entry(entry):
    """One evidence entry keeping its existing fields, or ``None`` when its own provenance is incomplete."""
    if not isinstance(entry, Mapping):
        return None
    source_id = entry.get("source_id")
    path = entry.get("path")
    start_line = entry.get("start_line")
    end_line = entry.get("end_line")
    if not _text(source_id) or not _text(path):
        return None
    if not _line(start_line) or not _line(end_line) or end_line < start_line:
        return None
    clean = {
        "path": path,
        "start_line": start_line,
        "end_line": end_line,
        "source_id": source_id,
    }
    for field in EVIDENCE_FIELDS:
        value = entry.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            return None
        if value:
            clean[field] = value
    return clean


def _evidence_key(evidence):
    return (
        evidence["source_id"],
        evidence["path"],
        evidence["start_line"],
        evidence["end_line"],
    )


def _join_evidence(first, second):
    seen = {_evidence_key(entry) for entry in first}
    joined = list(first)
    for entry in second:
        key = _evidence_key(entry)
        if key not in seen:
            seen.add(key)
            joined.append(entry)
    return joined


def _edge_key(step):
    qualifiers = tuple(sorted(step.get("qualifiers", {}).items()))
    return tuple(step.get(field) for field in EDGE_IDENTITY_FIELDS) + (qualifiers,)


def _text(value):
    return isinstance(value, str) and bool(value)


def _line(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1
