# Agent and contributor instructions

## Adopted standards

Read the [product documentation](docs/README.md), approved Issue, relevant Living Architecture and Living Specifications, and actual repository state.

Apply the applicable independently reviewed [DomainBricks engineering standards](https://github.com/Stellatopia/domain-bricks/tree/e6884a300eb341927b5dd091c747fc61a1171a60/docs/standards) adopted through [LoreLibrary #41](https://github.com/Stellatopia/lore-library/pull/41). Preserve previously adopted applicable requirements unless explicitly superseded. Changes to the adopted baseline require applicable independent review and approval.

DomainBricks is the authority for shared architecture, SDD, documentation, protected testing, review, security, agent execution and GitHub management requirements. Apply those requirements according to scope and risk, without duplicating or overriding them locally. Unreviewed skills and unrelated asset deliveries are not prerequisites.

## Product-specific decisions

- Use Python, FastAPI and PostgreSQL. Reuse the independently accepted [Python/PostgreSQL development environment](https://github.com/Stellatopia/domain-bricks/tree/d59ebb31ef111088f6230da5d27519679c8c1621/environments/python-postgresql) when applicable. Maintain a separate product dependency lock. Confirm actual consumer readiness and separate development/test, runtime and migration authority. Do not reprovision shared infrastructure or run destructive environment verification without authorization.
- Maintain product architecture and specifications at the locations defined in [product documentation](docs/README.md).
- Product-specific verification includes actual retrieval and source-reference resolution, resource authorization, stale or invalid references, separation of raw and derived material, evidence independence and revocation, and reproducible retrieval and grounding evaluation, where applicable.

## Project-specific governance

- Work within the approved repository, topic branch, execution scope, permissions, environment and tool/network/model budget. Apply the adopted stop and approval requirements. Writes to main, shared-history rewrites, unrelated repository changes and merge require separate authorization.
- Engineering Issues use English and Simplified Chinese descriptions, one stable ID, one hierarchy and one Project status. Sensitive cross-visibility relationships use approved private mappings.
- Use the Reviewer Bot for formal PR decisions under the adopted Review Standard, including mandatory independent pre-merge review and applicable CP6 independent acceptance. Merge requires authorized preflight of current revisions, Bot approval, blocking finding dispositions, CI and applicable independent acceptance; do not rely on native required-approval counts as a substitute.

## Delivery within approved scope

- **Outcome First** — Resolve the main delivery blocker. Evidence and analysis support a working result.
- **Happy Path First** — Name the smallest useful success case. Reproduce bugs first. Preserve approvals, test-first baselines, safety, data integrity and core invariants throughout. Run the main flow early, then required boundary, failure and regression checks.
- **Continuous Execution** — Implement, test and repair within authority. Respect existing stop rules, continue independent work and change course when retries yield no new evidence.
- **Minimum Sufficient Solution** — Reuse existing capabilities. Defer unrelated optimization and speculative abstractions.
- **Delivery Evidence** — Give the revision, reproducible steps, observed results and gaps. Local tests alone cannot establish business success or independent acceptance.

For each dispatch, launch or continuation, include the outcome, runnable scenario, mandatory checks, deferrals, authorized actions and stop conditions. Carry applicable rules inline when context loading is disabled. Resume from verified progress.
