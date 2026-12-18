"""Reverse dependency map with cycle-safe transitive traversal.

IDs are opaque JSON values (normally strings). Inputs are read-only and no
state is cached across calls.
"""


def build_reverse(dependencies):
    """Return ``{required_id: [derived_id, ...]}`` with direct reverse edges.

    ``dependencies`` maps each derived ID to the list of IDs it requires.
    Requirement order is preserved; repeated requirements are harmless because
    traversal deduplicates.
    """
    reverse = {}
    for derived, required in dependencies.items():
        for dep in required:
            reverse.setdefault(dep, []).append(derived)
    return reverse


def traverse(reverse, seeds):
    """Return the seeds plus every node reachable over reverse edges.

    Iterative depth-first traversal with a visited set, so cycles and
    self-loops terminate. Nodes without reverse edges are leaves.
    """
    reached = set()
    stack = list(seeds)
    while stack:
        node = stack.pop()
        if node in reached:
            continue
        reached.add(node)
        stack.extend(reverse.get(node, ()))
    return reached
