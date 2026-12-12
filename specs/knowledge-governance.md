# Knowledge Network governance requirements

Requirements: [LL-F23](https://github.com/Stellatopia/lore-library/issues/13), [LL-F24](https://github.com/Stellatopia/lore-library/issues/14), applicable to federation F29–F33/F35/F36. Owner scope clarification: personal knowledge libraries remain autonomous; initial admission to the Knowledge Network and every subsequent operation in or affecting the network must satisfy the applicable trust and governance checks. This document replaces the former mandatory single-library review workflow and snapshot-scoped claim database proposal. Prior designs remain in Git history only, not implementation requirements.

## Authority and boundaries

- The personal library owns its originals, local edits and maintenance. No mandatory local Candidate, Review, Publication, full-history ledger, curated claim packet or network membership prerequisite. Personal decisions do not automatically certify knowledge for network use.
- The Knowledge Network owns network membership, approved share scope, network-visible revisions, cross-library source mapping and decisions about network publication, use and revocation. An independent library may have private material even after joining. Any local operation affecting shared material must be reflected through the network checks before a changed revision can become visible; unrelated private operations stay local. Joining never transfers ownership or grants unconditional read/write access.
- LightRAG is the initial retrieval/index adapter direction, not the source, authorization, review or trust authority. Verify actual adapter capabilities before choosing an integration; no implied native feature or mandatory external dependency for a personal library.

## Mandatory checks throughout membership

Checks apply on initial admission and every subsequent network operation according to its actual scope and risk. Do not confuse an initial admission approval with perpetual approval of later content or permissions.

| Operation | Required outcome |
| --- | --- |
| Initial admission / rejoin | Establish actual library identity, owner authorization, approved share scope, source provenance/version/integrity, network policy eligibility and accountable decision. Unapproved material is not indexed or served. |
| Share / publish / update / synchronize / reindex | Verify current authorization, precise shared revision, source mapping, integrity, freshness/applicability and applicable review/evidence policy. Changes must not silently inherit a prior revision's trust or approval. Stage or reject unverified changes; only eligible material is network visible. |
| Network search / query / source resolution / cache | Enforce actual membership/share/access state and eligible revisions at serving time; retain attribution, applicable conflict/insufficiency and independence limitations; never return revoked or unauthorized content or treat a stale index as authority. |
| Network writes / maintenance | Verify actor, target-library authority, permitted write scope, source provenance and applicable review/publication requirements. Owner decision and network publication are separate. No unauthorized mutation or implicit publish. |
| Unshare / revoke / remove membership | Authenticate/authorize the withdrawal and immediately stop serving affected network material; propagate revocation through mapping, index and cache. Do not require a semantic review or block withdrawal pending synchronization. Retain only permitted audit evidence; no fallback to stale copy. |

If a required check cannot be established, fail closed for the affected network operation or material, without stopping unrelated local use. Record decisions and actual revision/provenance sufficient for governance; never claim a semantic review guarantees truth. No mandatory human approval for every read: the policy must establish authorization, eligibility and appropriate evidence checks on every operation, with review depth based on the operation. No network governance implementation, storage schema, API, scheduler or enforcement mechanism is selected yet.

## Evidence semantics to preserve in later network design

Maintain canonical source library/edition/version/digest and exact original ranges. Distinguish actual source integrity from source credibility, applicability, support and semantic correctness. Express supports, contradicts, context-only, conflict and insufficient evidence; preserve recorded uncertainty and unknown provenance. Multiple copies of a common source are not independent corroboration; unknown independence is not confirmed independence. Do not use majority vote to erase a conflict or a passing evaluation to confer authorization. Evidence must be scoped to the actual shared revisions, not mutable latest content. Revocation/permission changes must constrain both current results and access to historical material, including derived indexes and caches. Neither an index score nor a model assertion is proof of truth.

## Deferred detailed design

Discuss Knowledge Network only after personal-library design completion. Reuse F21/F22 identity and consistency contracts; use actual F29–F33 requirements to define membership/share/revision flow, F36 for real cross-trust-domain authorization, F35 for minimal UI. Establish LightRAG feasibility and exact index/source mapping, update/revocation behavior, minimum review policy and scoped evidence model before selecting schemas, APIs or protected test baseline. F25 local maintenance remains owner-directed; network maintenance must use the same governance boundary.

Future acceptance must prove initial admission rejects ineligible material, subsequent unapproved changes do not leak, each read/write checks current authorization, conflict and common-origin evidence remain distinguishable, withdrawal/leave removes network visibility even when synchronization fails, and the personal library continues independently. No CP1/CP2, executable baseline, implementation authorization or acceptance claim. 
