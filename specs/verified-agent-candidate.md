# Opt-in verified submission (#62, proposed)

The existing POST to a library's sources with a filename admits a candidate media type
`application/vnd.lore.agent+json` **only** with `Submission: agent-verified`.
Use the same access boundary as the upload. The marker grants no authority. The existing
octet-stream and legacy agent digest behavior remain available. Do not put claims into headers.
Send a UTF-8 JSON object with exactly these fields, no duplicate keys or non-integral numbers.

- `original` contains standard Base64 bytes. The existing 1 MiB, format and filename limits apply.
- `sha256` is the original's lowercase hex digest. A separate Digest header is refused.
- `save` must be literal true from the caller.
- `statements` is a list of up to 100 locator and claimed_text pairs. Empty means no claim.

The whole envelope is limited to 1,500,000 bytes within the existing 15 second upload deadline.
Validate the entire submission, including on replay, before publication. Incorrect claims, mixed
markers or missing intent return 422 without saving. A body past the transport ceiling returns 413.
Success returns the existing source record, Source-Reused and Verified-Statements count. No
publication of derived entries or new persistence for the claim list is included. The response
attests to location and text equality only. Publication date and knowledge validity are separate.
Before adoption, independently review the candidate contract, resource budget, and migration
from the optional legacy digest. Roll back to ordinary uploads by disabling the new client path.
