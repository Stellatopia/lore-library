# Library management specification

Requirement: [LL-F17](https://github.com/Stellatopia/lore-library/issues/7).

## Scope

A trusted single-user installation supports independent creation, browsing, metadata changes, archive and restore of multiple logical knowledge libraries. A newly created library is empty. This capability does not implement file ingestion, physical content storage, indexing, extraction, retrieval, federation, UI, export/import, migration between installations, permanent deletion or multi-user identity/authorization. Library identity and ownership remain independent of names and deployment location.

## Behavior

| ID | Requirement |
| --- | --- |
| LIB-01 | Create a library with a server-generated UUID, validated name and optional description. Its initial status is active and revision is 1. Duplicate display names are permitted; IDs are unique. Return success only after commit. |
| LIB-02 | Read a library by UUID regardless of lifecycle status. Return not found for an unknown valid UUID. |
| LIB-03 | List libraries; default active only, optionally archived or all. Sort by created_at ascending then id ascending, with offset pagination. Default limit 50, allowed 1–100; offset default 0, allowed 0–2147483647. Return items and next_offset (null if no further results). Each request observes its own database snapshot; no cross-page snapshot guarantee. |
| LIB-04 | Change name and/or description of an active library. ID, creation timestamp and status cannot be changed through PATCH. Require the current strong ETag in If-Match; an actual change increments revision once and updates updated_at. A valid no-op preserves revision and timestamps. Reject metadata changes to archived libraries with conflict. |
| LIB-05 | Archive an active library and restore an archived library through explicit commands. Preserve ID, metadata, creation timestamp and any owned data. Require current If-Match. Actual transitions increment revision once and update updated_at; repeating a command in the same state with the current ETag is a no-op. Archived libraries are not returned by the default list. No permanent-delete endpoint. |
| LIB-06 | Names are trimmed of surrounding whitespace, then 1–120 Unicode code points; descriptions are null or strings up to 2000 code points (not trimmed). Reject U+0000 in either field. Omitted create description defaults to null; omitted PATCH fields are unchanged; explicit null clears description but is invalid for name. Empty PATCH and unknown mutation fields are invalid. |
| LIB-07 | All mutations target exactly one library by ID and use an atomic transaction. Concurrent writes using the same current revision cannot both change state. No change leaks into another library. Persisted state survives a new service process. |
| LIB-08 | Reject invalid input and missing/stale write preconditions, map errors without exposing internal SQL, credentials or stack traces. Database failures must not report success. If commit outcome is unknown, return the distinct commit-outcome-unknown problem and do not automatically replay a mutation. For a known library ID the client reads current state before deciding on a new operation. Create has no idempotent replay or guaranteed reconciliation of an unknown result; the client may inspect the list and must not blindly retry. Each successful create request creates a distinct library. |
| LIB-09 | Validate configuration and required schema/database availability at startup, use runtime credentials, and keep migration authority separate. Use bounded connection/statement waits, release owned resources, and fail startup on invalid required configuration or missing/incompatible schema. Local trusted single-user use only; no multi-user authorization claim. |

## Resource and contract

See [OpenAPI contract](contracts/library-management.openapi.json). HTTP major version v1; application JSON DTOs use snake_case. A Library contains id, name, description, status, revision, created_at and updated_at. Timestamps are server-generated UTC instants; created_at is immutable and updated_at is nondecreasing. ETag is the quoted decimal revision (e.g. "1"), scoped to the addressed resource. Return ETag on create, read and successful mutations; list items include revision. If-Match requires exactly one strong quoted positive integer; missing is 428, invalid form (including wildcard, weak or multiple tags) is 422, stale is 412. For valid input, unknown resource precedes stale/state checks; stale precedes state conflict. POST create returns 201 and Location; reads and mutations return 200. Application errors use RFC 9457 Problem Details with stable type, title and status. Malformed JSON is 400; other invalid input is 422; not found 404; archived metadata conflict 409; stale precondition 412; missing precondition 428; persistence unavailable 503; unknown mutation commit outcome 503 (distinct problem type, not applicable to GET); unexpected internal failure 500. No generic success envelope. No authentication scheme for this local-only API.

## Test criteria

Tests must use actual PostgreSQL for persistence, constraints, transactions, migrations and isolation. Reuse API integration tests rather than duplicating equivalent unit tests. Use synthetic records and the dedicated test database; no shared database reset or dev-data deletion. This table defines the proposed protected behavioral criteria; executable test locations, revision and actual evidence are recorded with the implementation.

| Test | Requirements | Scenario and oracle |
| --- | --- | --- |
| F17-T01 | LIB-01/02/06 | Create two libraries with identical names; distinct UUIDs, normalized names, initial revision/status, 201 Location/ETag, correct GET and committed rows on new connection. |
| F17-T02 | LIB-03/05 | Seed active and archived libraries; check default/explicit filters, stable order including tied timestamps, page limits, continuation and empty/final page; no excluded items. |
| F17-T03 | LIB-04/06/07 | Update only supplied fields, clear description, verify ID/creation timestamp unchanged, actual revision increment and valid no-op unchanged; second library remains identical. |
| F17-T04 | LIB-05/07 | Archive, list exclusion, GET retained metadata, conflict on archived PATCH, archive no-op, restore, restored default visibility, stable ID and no permanent deletion operation. |
| F17-T05 | LIB-02/06/08 | Invalid UUID, missing valid resource, name trim/length boundaries, description limits/null, NUL, empty/unknown/forbidden fields, malformed JSON, invalid paging/status. Assert status/problem media type and no mutation. |
| F17-T06 | LIB-04/05/07/08 | Missing, malformed and stale If-Match; two concurrent actual writes from one revision: exactly one actual state change, other rejected as stale. Verify revision and durable state. |
| F17-T07 | LIB-07/09 | Reconnect/recreate service process against same database; durable records and IDs; verify actual test database identity and other product/environment connection denial using existing evidence plus targeted consumer checks. |
| F17-T08 | LIB-01/07/08 | Trigger real transaction failure before commit; no success response, no partial mutation; verify committed state through separate connection. Dependency unavailable/error mapping and redaction; unknown outcome is not blindly retried. |
| F17-T09 | LIB-09 | Fresh migration on authorized disposable test database, repeat migration no-op, a failed migration rolls back its own changes and version record, preserving previously committed migrations; runtime login can use tables but cannot perform DDL. Invalid config/schema and unavailable database prevent startup; resource cleanup after requests and shutdown. After a transient runtime dependency failure, subsequent requests can succeed once the dependency is available again; no background recovery service or automatic mutation retries required. |
| F17-T10 | LIB-01–09 | Validate complete OpenAPI 3.1 contract and examples using pinned compatible validator; compare actual routes, DTOs, statuses and headers; representative HTTP flow on loopback. |

No browser or external AI provider is required. No upgrade-from-prior-release case exists for the first schema; migration repeat and failure are still required. No real multi-user or external authorization scenario is claimed. Run required tests first against unchanged behavior where meaningful, capture Red/Green and affected regression, record revisions, commands, actual exit status, pass/fail/skip/not-run counts and limitations. Required failures block acceptance. 
