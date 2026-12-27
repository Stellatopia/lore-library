"""Cross-library screening of one admitted #524 snapshot, before graph grouping."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace

from lore_library.files_candidates import Candidate, entity_candidates
from lore_library.files_mentions import Mention, SourceRef
from lore_library.network.entity_decision import MAX_PAIRS


@dataclass(frozen=True)
class NetworkCandidates:
    pairs: tuple[tuple[dict, dict], ...]
    ambiguous: tuple[tuple[dict, dict], ...]
    # Same order as pairs followed by ambiguous, including all located role evidence.
    evidence: tuple[Candidate, ...]
    truncated: bool


def _mention(hit):
    source = SourceRef(
        hit["library_id"], hit["source_id"], hit["version"], hit["content_sha256"], hit["path"]
    )
    return Mention(
        source,
        hit["name"],
        hit["line"],
        hit["column"],
        hit["end_column"],
        hit["context"],
        hit["context_offset"],
    )


def network_candidates(
    network_id: str,
    hits: Iterable[dict],
    *,
    relations: Iterable[dict] = (),
    changed: Collection[SourceRef] | None = None,
    limit: int = MAX_PAIRS,
) -> NetworkCandidates:
    """Use only current, approved #524 hits. The caller owns the snapshot and admission.

    Omit changed for a first pass. An empty set requests no comparisons.
    The graph limit applies only to cross-library pairs. The #637 screening
    budget also counts intra-library matches, so propagate its truncation.
    """
    if type(limit) is not int or not 0 <= limit <= MAX_PAIRS:
        raise ValueError(f"limit must be between 0 and {MAX_PAIRS}")
    raw = {_mention(hit): hit for hit in hits if hit["network_id"] == network_id}
    mentions = list(raw)
    # Relations can enrich an admitted position but cannot introduce a new one.
    for row in relations:
        for role in ("subject", "object"):
            endpoint = row[role]
            hit = endpoint["mention"]
            if endpoint["status"] != "located" or hit["network_id"] != network_id:
                continue
            mention = _mention(hit)
            if raw.get(mention) != hit:
                continue
            for key in endpoint["citations"]:
                mentions.append(
                    replace(
                        mention,
                        article=row["article"],
                        citation=key,
                        role=role,
                        entity_type=endpoint["type"],
                        relation=row["position"],
                    )
                )

    if changed is None:
        changed = {mention.source for mention in raw}
    screened = entity_candidates(mentions, changed=changed)
    truncated = screened.truncated
    pairs, ambiguous, same_names, other_names = [], [], [], []
    for candidate in screened.pairs:
        left, right = candidate.left[0], candidate.right[0]
        if left.source.library_id == right.source.library_id:
            continue
        if len(pairs) + len(ambiguous) == limit:
            truncated = True
            break
        # #637 keeps the raw hit first. Pass the exact #524 dictionaries to #525.
        pair = (raw[left], raw[right])
        if left.name.casefold() == right.name.casefold():
            pairs.append(pair)
            same_names.append(candidate)
        else:
            ambiguous.append(pair)
            other_names.append(candidate)
    return NetworkCandidates(tuple(pairs), tuple(ambiguous), tuple(same_names + other_names), truncated)
