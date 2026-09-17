# 93 — Synchronize V2 readiness documentation and tracker status

**Type:** documentation / architecture / operator-studio

**What to build:** Make the Research Studio V2 contract, README, implementation map, and ticket status tell one consistent story about what is implemented, what is unavailable, what is only partially qualified, and what still blocks a complete V2 migration.

**Blocked by:** None — the current implementation and audit evidence are available.

**Status:** ready-for-agent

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

- [ ] The current V2 contract contains a dated readiness snapshot and explicit release-tier definitions.
- [ ] The V2 README no longer calls implemented Data, configuration, benchmark, search, and Results behavior generic placeholders; it names the remaining limitations honestly.
- [ ] The implementation map contains a current status snapshot for Tickets 58–61 and 62–93, including partial capacity qualification and Ticket 67 `wontfix`.
- [ ] The readiness matrix identifies the evidence required before candidate decision, migration cutover, or operational qualification can be claimed.
- [ ] All links to tickets and reports resolve, and a documentation-only verification passes.
- [ ] Known low-priority warning/label debt from the audit is recorded in the appropriate place without being silently presented as fixed.

## Non-goals

- Do not mark Tickets 58–61 or the capacity qualification resolved merely by changing prose.
- Do not remove historical audit reports or rewrite historical ticket Answers.
- Do not create a parallel domain glossary or change backend authority boundaries.

## Verification and handoff

Run the repository documentation/profile verification and inspect every changed link. The Answer must state which documentation is current, which historical statements remain intentionally preserved, and the next unblocked implementation frontier.
