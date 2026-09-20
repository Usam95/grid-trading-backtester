# 93 — Synchronize V2 readiness documentation and tracker status

**Type:** documentation / architecture / operator-studio

**What to build:** Make the Research Studio V2 contract, README, implementation map, and ticket status tell one consistent story about what is implemented, what is unavailable, what is only partially qualified, and what still blocks a complete V2 migration.

**Blocked by:** None — the current implementation and audit evidence are available.

**Status:** resolved (2026-09-20)

## Why this ticket exists

The V2 README still describes several implemented Data-through-Results capabilities as placeholders. The implementation map contains historical planning statements that no longer match the resolved status of later tickets. The audit also found that the repository references an ADR location that is absent in the current checkout.

This creates practical delivery risk: a future agent can repeat completed work, skip the actual Tickets 58–61 frontier, or mistake partial capacity evidence for release readiness. The documentation must preserve historical findings while adding a clearly dated current snapshot.

## Required behaviour

- The V2 UI contract records the current implementation baseline for project shell, Data, regime-aware configuration, benchmarks, durable search, and Results.
- The contract explicitly distinguishes research-only workflow readiness from complete V2 evidence-product readiness, migration cutover, capacity qualification, candidate selection, and promotion authority.
- The README and map identify Tickets 58–61 as the remaining primary product frontier and Tickets 90–93 as audit follow-up.
- Resolved/wontfix/open statuses and blocking edges agree with the ticket files; historical narrative is retained but labelled as historical where needed.
- A compact readiness matrix links each capability to its backend authority, user-facing destination, verification evidence, and blocking ticket.
- Documentation uses the canonical domain vocabulary and does not imply profitability, Paper/Testnet/live authority, or automatic promotion.
- The ADR/context documentation gap is either resolved by adding the intended decision index or explicitly recorded as a repository limitation with an owner.

## Acceptance criteria

- [x] The current V2 contract contains a dated readiness snapshot and explicit release-tier definitions.
- [x] The V2 README no longer calls implemented Data, configuration, benchmark, search, and Results behavior generic placeholders; it names the remaining limitations honestly.
- [x] The implementation map contains a current status snapshot for Tickets 58–61 and 62–93, including partial capacity qualification and Ticket 67 `wontfix`.
- [x] The readiness matrix identifies the evidence required before candidate decision, migration cutover, or operational qualification can be claimed.
- [x] All links to tickets and reports resolve, and the changed-Markdown documentation check passes; the repository docs profile was run and its unrelated baseline failure is recorded in the Answer.
- [x] Known low-priority warning/label debt from the audit is recorded in the appropriate place without being silently presented as fixed.

## Non-goals

- Do not mark Tickets 58–61 or the capacity qualification resolved merely by changing prose.
- Do not remove historical audit reports or rewrite historical ticket Answers.
- Do not create a parallel domain glossary or change backend authority boundaries.

## Verification and handoff

Run the repository documentation/profile verification and inspect every changed link. The Answer must state which documentation is current, which historical statements remain intentionally preserved, and the next unblocked implementation frontier.

## Answer

Resolved the V2 readiness documentation synchronization on
`codex/ticket-93-v2-readiness-documentation`.

- Updated the [Research Studio V2 UI contract](../research-studio-v2-ui-contract.md)
  with the dated 2026-09-20 snapshot, five distinct readiness tiers, and a
  capability/authority/destination/verification/blocker matrix. It records the
  implemented Data-through-Results workflow, the bounded Ticket 92 capacity
  decision, the missing Tickets 58–61 product frontier, and the research-only
  authority boundary.
- Updated the [V2 README](../../../gridlab-studio/frontend-research-v2/README.md)
  to describe implemented Data, regime-aware configuration, benchmarks, search,
  persistent jobs, and Results behavior as real backend-owned capabilities. It
  calls out the interim JSON detail view and explicitly identifies the missing
  grid/trade explorer, robustness composition, candidate handoff, and migration
  parity.
- Reconciled the [implementation map](../map.md) with the current ticket files:
  Tickets 58–61 are the remaining `ready-for-agent` product frontier; Tickets
  62–66 and 68–92 are resolved; Ticket 67 remains user-declined `wontfix`; and
  Ticket 90 is resolved. Planning-time “next” language and older audit/history
  are intentionally preserved and labelled rather than rewritten.
- Recorded the current bounded capacity result and the unresolved warning/label
  debt: Pydantic `schema` field-shadow warnings, Starlette/httpx and FastAPI
  deprecations, Node colour-environment warnings, and the hard-coded historical
  benchmark label. The absent `docs/adr/` location is recorded as a repository
  limitation; no ADR index or decision was invented.

Verification evidence:

- `\.venv\Scripts\python.exe tools\verify.py --profile docs` — run; exit 1 because its repository-wide static-quality baseline reports pre-existing formatting, lint, and typing findings in unrelated backend/engine/tool files. No changed documentation file was listed in those findings.
- Changed-Markdown link/path check — passed for the contract, README, map, and
  Ticket 93 links; all referenced ticket, source, test, and report paths exist.
- `git diff --check` — passed.

No product code, generated frontend bundles, historical audit report, or prior
ticket Answer was changed. The repository-wide docs profile remains a known
verification limitation caused by pre-existing quality-baseline debt; it is not
silently presented as a pass. This prose change does not resolve Tickets 58–61,
grant candidate/promotion readiness, qualify the full canonical 10,000-trial
workload, or grant Paper/Testnet/live authority. The next unblocked
implementation frontier is Ticket 58, with Ticket 59 also unblocked by its
resolved 55/57/82/83 prerequisites; the safe sequence remains `58 -> 59 -> 60
-> 61`.
