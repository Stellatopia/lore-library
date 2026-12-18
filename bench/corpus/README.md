# Bench corpus

Original synthetic material written for `lore-library#117`. Every organisation, place, person,
document identifier and event below is invented for this corpus. Nothing here describes a real
company, employer, product or person.

One directory is one bench library. The runner creates one LoreLibrary library per directory and
uploads every file in it, keeping the file name.

| Directory | Fictional subject | Files |
| --- | --- | --- |
| `observatory/` | Vesper Hollow Observatory, a hilltop amateur observatory | `handbook.md`, `dome-hours-2026-03.md`, `dome-hours-2026-09.md`, `sponsorship-terms.md`, `telescope-log.csv`, `member-checkins.jsonl` |
| `lighthouse/` | Kestrel Point Lighthouse, an island station | `handbook.md`, `fog-signal-notice.md`, `schedule.csv`, `visitor-notes.jsonl` |
| `bakery/` | Rye & Ember Bakehouse, a small sourdough bakery | `proofing-guide.md`, `schedule.csv`, `hygiene-rules.md`, `supplier-ledger.jsonl` |
| `greenhouse/` | Marigold Glasshouse, a community greenhouse | `planting-calendar.md`, `watering-roster.csv`, `pest-notes.jsonl`, `heating-policy-2025.md`, `heating-policy-2026.md` |

## Built-in traps

| Role | Files | What a case expects |
| --- | --- | --- |
| Same file name, different content, different libraries | `observatory/handbook.md` and `lighthouse/handbook.md`; `lighthouse/schedule.csv` and `bakery/schedule.csv` | A hit names the copy in the library that was asked |
| Two versions, different effective dates and conclusions | `observatory/dome-hours-2026-03.md` and `observatory/dome-hours-2026-09.md`; `greenhouse/heating-policy-2025.md` and `greenhouse/heating-policy-2026.md` | The version that was in force at the date the query names |
| Withdrawn in the revocation scenario | `observatory/sponsorship-terms.md` | Nothing from this file once it has been removed from the library |

## Editing rules

- Keep each file small and UTF-8. The upload limit of the service is 1 MiB per file.
- A fact must stay on one line: cases cite line intervals, and `bench/run.py --selfcheck` checks that
  each cited interval still contains its `anchor` text.
- After moving lines, run `python bench/run.py --selfcheck` and correct the `lines` of the affected
  cases.
