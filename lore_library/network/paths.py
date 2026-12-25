"""One explicit step out of a confirmed concept (issue #421).

A read-only lookup over the relations the caller has already verified. Each relation is shaped like
a ``concept-relation`` row of ``lore/relations.jsonl`` with the resolved identities the upstream
step supplies: ``subject_id`` and ``object_id`` are the two concept identifiers, ``library_id`` is
the owning library, and ``verb``, ``qualifiers`` and the relation's own ``evidence`` keep the
fields and meaning of ``files_relations``. An edge is only returned on its own evidence, meaning
at least one evidence entry carrying ``source_id``, ``path`` and an original line range
``start_line``-``end_line``; endpoint provenance, another relation's evidence, or a same-named
concept with a different identifier never fills an edge in.

Directions are preserved as the original relation wrote them. This module reads no library, builds
no index, merges no entities across libraries, recurses nowhere, and calls no HTTP endpoint, model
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
