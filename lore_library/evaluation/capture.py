"""Explicit non-behavior seams for the PR #49 private capture scope.

Every seam rejects: capture is an unapproved increment. They exist so the executable baseline
fails on the named behavior instead of on a missing module.
"""

SCORER_REVISION = "capture/0"


def capture_config_from_env(env):
    """CAP-03: not implemented; partial or invalid capture configuration is refused here."""
    raise NotImplementedError("private observation capture is not implemented")


def build_snapshot(articles):
    """CAP-02: not implemented."""
    raise NotImplementedError("private observation capture is not implemented")


def write_observation(root, observation):
    """CAP-03: not implemented."""
    raise NotImplementedError("private observation capture is not implemented")
