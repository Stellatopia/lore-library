"""Eligibility for a previously computed derivative, for the owner's local lab only."""

import hashlib
import json

from cache_basis import solve as reusable
from current_basis import solve as classification
from effective_dates import in_window, parse_date, parse_window
from evidence import choose_ref
from impact_tally import solve as tally


def evaluate(library, sources, links, kinds, resolve, *, subject, as_of, cached=None):
    """Only trusted, complete dependency snapshots. Return owner metrics and keys, never answer text.

    Rebuild from currently permitted, independently resolved originals on every invocation.
    A derivative becomes eligible only after *all* dependencies do. Cycles and missing inputs
    remain ineligible. This protocol does not implement an answer store.
    """
    day = parse_date(as_of)
    if set(links) != set(kinds) or set(links) & set(sources):
        raise ValueError("ambiguous dependencies")
    provenance = {}
    unavailable = False
    for name, source in sources.items():
        status = classification(
            dict(
                actor=subject,
                readers=source["readers"],
                excluded=source["excluded"],
                removed=source["removed"],
                applicable=in_window(parse_window(source["window"]), day),
                available=True,
            )
        )
        if status != "current":
            continue
        try:
            verified = choose_ref(
                library, {"source_refs": [source["ref"]]}, [], resolve, lambda text: bool(text.strip())
            )
        except OSError:
            unavailable = True
            continue
        if verified:
            provenance[name] = {name: verified}

    remaining = set(links)
    eligible = {}
    hits = []
    while remaining:
        ready = {k for k in remaining if links[k] and all(dep in provenance for dep in links[k])}
        if not ready:
            break
        for name in sorted(ready):
            inputs = {key: value for dep in links[name] for key, value in provenance[dep].items()}
            inputs[name] = dict(dependencies=sorted(set(links[name])), kind=kinds[name])
            provenance[name] = inputs
            basis = []
            for key, value in sorted(inputs.items()):
                serialized = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
                basis.append([key, hashlib.sha256(serialized).hexdigest()])
            token = dict(subject=subject, library=library, day=as_of, basis=basis)
            if not reusable([token, token]):
                raise ValueError("invalid token")
            eligible[name] = {"target": name, **token}
            if isinstance(cached, dict) and cached.get("target") == name:
                actual = {k: v for k, v in cached.items() if k != "target"}
                if reusable([actual, token]):
                    hits.append(name)
        remaining -= ready
    impact = tally([kinds, list(remaining), []])
    if impact is None:
        raise ValueError("unknown derivative")
    return dict(eligible=eligible, hits=hits, impact=impact, unavailable=unavailable)
