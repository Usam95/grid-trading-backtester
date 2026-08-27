# 53 — Bind Data selections to Research projects

**What to build:** Let the operator acquire or inspect backend-owned market data,
select one symbol and admissible range, and bind those exact identities to the
open Research project so downstream research cannot silently use different data.
This is the first real workflow slice built **inside the Research Studio V2
frontend** established by Ticket 62 — it replaces the honest Data placeholder,
not the Classic Data workspace.

**Blocked by:** 63 — Refine the Research Studio V2 guided shell.

**Status:** ready-for-agent

## Frontend target (Research Studio V2)

Implement the Data destination in the Research Studio V2 app
(`gridlab-studio/frontend-research-v2/`, served at `/research-v2/`), following
the Ticket 62 boundaries: the Shared Studio backend stays authoritative for
inventory, coverage, readiness, ranges, acquisition, quality, and binding; V2
renders typed backend results and forwards typed commands only. Do not import
Classic UI (the executable architecture guard must keep passing) and do not
recompute readiness or availability in the browser. The Classic Data workspace
remains available and unchanged; cutover has not occurred.

Follow `research-studio-v2-ui-contract.md`. Replace the approved Data empty state
with this real vertical slice while preserving the shared product header,
compact project context, workflow navigation, jobs affordance, light visual
system, and responsive/accessibility behaviour established by Ticket 63.

## Current problem

The existing Data workspace already exposes production archive inventory,
coverage, descriptive analysis, strict replay ranges, acquisition, and quality
evidence. The migration must reuse that authority while turning the selection
into durable project context. Descriptive coverage and strict replay readiness
must remain distinct.

## Required behaviour

- Present dataset inventory, symbol, quote asset, official availability,
  downloaded analysis coverage, partition/row counts, freshness, findings,
  readiness, strict replay ranges, and exact blocking reasons from the backend.
- Support the existing full-history symbol acquisition and bounded descriptive
  analysis paths without duplicating archive inventory in the browser.
- Bind one backend-reported dataset identity and one selected range identity to
  the project. Record the role of the range: descriptive-only or strict replay.
- Changing the dataset or range after downstream immutable work exists must not
  rewrite that work. The backend must either create a new project revision and
  mark dependent drafts stale or reject the change with a clear consequence.
- Research may proceed to executable replay/search only with a continuous
  backend-verified strict range. Partial official data remains available for
  descriptive analysis with its exact findings.
- Candles are never interpolated, forward-filled, or invented. Downsampling and
  derived measures remain backend-owned.
- Provide a clear `Use in Research` action and an equally clear route back to
  manage or repair data.

## Acceptance criteria

- [ ] An operator can choose a backend-listed symbol and strict range, attach it
  to the current project, refresh, and see the same identities in Research.
- [ ] A descriptive-only range can be analysed but cannot be admitted to an
  executable research project; the exact backend reason is visible.
- [ ] Archive-wide problems do not incorrectly block a clean selected symbol.
- [ ] Dataset/range replacement cannot mutate or relabel completed jobs and
  results; stale dependent drafts are handled explicitly.
- [ ] Acquisition progress, cancellation/reconnection, quality findings, and
  readiness remain backend facts.
- [ ] Tests cover clean selection, partial descriptive data, blocked strict
  replay, symbol-specific readiness, refresh, and stale-dependency handling.

## Non-goals

- Do not add strategy parameters or execute a backtest/search.
- Do not redesign archive storage or weaken existing production-data validation.
- Do not infer readiness from fixture counts or browser calculations.

## Verification and handoff

Use focused dataset API/service tests, project-binding contract tests, affected
Research Studio V2 frontend tests, and a real-backend V2 browser flow from the
Data destination to the Research project summary. State whether test evidence
used fixtures or admitted production data.

The primary agent owns backend authority, identity/revision semantics,
integration, review, and final acceptance. It may use GPT-5.4 mini or another
cheaper capable worker for bounded presentation or focused test tasks, but must
review the complete diff and personally verify every acceptance criterion.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets
  52, 62, and 63 merged
- Feature branch: `codex/ticket-53-data-project-binding`
- Required commit message: `feat(studio): bind data selections to research projects`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-53-data-project-binding
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-53-data-project-binding
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 54 is the next ticket.
