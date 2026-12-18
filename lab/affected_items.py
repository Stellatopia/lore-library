"""Affected-items plan for withdrawn sources: review vs keep among visible IDs."""

import dependency_map


def solve(x):
    """Return ``{'review': [...], 'keep': [...]}`` for ``x = [dependencies, excluded, visible]``.

    A visible ID goes to ``review`` when it is excluded itself or when any
    required ID, directly or through invisible intermediates, is excluded;
    a single excluded requirement is enough (alternate sources do not rescue
    it). Required IDs absent from ``dependencies`` and not excluded are
    available originals. Every other visible ID goes to ``keep``. Both lists
    are sorted and distinct; invisible IDs are never reported.
    """
    dependencies, excluded, visible = x
    affected = dependency_map.traverse(dependency_map.build_reverse(dependencies), excluded)
    shown = set(visible)
    return {
        "review": sorted(shown & affected),
        "keep": sorted(shown - affected),
    }
