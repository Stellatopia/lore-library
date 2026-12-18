# Intake with withdrawal (#62, #60, proposed)

For an Agent retry, use an active match of the same bytes in the same library, under the library
lock. When matches exist only in history, return 409 without an identifier, restoring anything or
advancing the corpus. A direct explicit new upload is independent. Replacement remains a separate
owner operation. Do not infer applicability dates from the technical version.

Recheck on disposable PostgreSQL with QMD and synthetic input. Run the source, intake and lifecycle
groups plus tests/test_submission_lifecycle.py and tests/test_lc03_projection.py. The older LC-03
assertion on returned title is still red. See lc03-withdrawal-candidate.md. Leave the baseline intact.

For a separate CLI acceptance check set LL59_ROOT to the checkout of #90 at
586a5abb6aa26e3ef78366d324f513f8cf30ae73. Run pytest -q tests/cli_candidate_ll59.py in the
same fixture environment. Expect the exact original UUID, SHA and second line before and after
restart and no hits after withdrawal. The CLI and server run in separate processes.
