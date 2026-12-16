# ST-P1-BATCH-001 isolated evidence experiments

Base 91c461e. No deployed API change or protected baseline change. Candidate only.
The #48 QA baseline, #50/#54 lifecycle and #52/#55 query work stay on their own revisions.
F20 retains its exact rank. Test the snippet first. If insufficient, use F19 scan on the selected
same-library page and its scoped source catalog. Submit precise UUID, version, hash and inclusive
span to F22. Unrelated but authentic facts must not support the answer. No fallback to guessed text.
Only v1 immutable originals are supported by this baseline. A mutable source model would need
a page-generation snapshot of each source version. Relevance is a deterministic predicate for
the two synthetic color questions, not a general semantic judge.

Run from lab with the base Python environment: PYTHONPATH=.. python -m unittest -v
