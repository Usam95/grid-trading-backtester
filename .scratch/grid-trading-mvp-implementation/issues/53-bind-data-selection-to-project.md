# 53 — Bind Data selections to Research projects

**What to build:** Let the operator acquire or inspect backend-owned market data,
select one symbol and admissible range, and bind those exact identities to the
open Research project so downstream research cannot silently use different data.

**Blocked by:** 52 — Establish the Research project spine.

**Status:** needs-info — revise this ticket to target the Research Studio V2 frontend before implementation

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
frontend tests, and a browser flow from Data selection to the Research project
summary. State whether test evidence used fixtures or admitted production data.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 52 merged
- Feature branch: `codex/ticket-53-data-project-binding`
- Required commit message: `feat(studio): bind data selections to research projects`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-53-data-project-binding
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. If Ticket 54 landed concurrently,
first merge the updated integration branch into this feature branch and rerun
affected tests. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-53-data-project-binding
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. Ticket 55 becomes eligible only when both Tickets 53 and 54
are complete and merged; otherwise report Ticket 54 as the remaining blocker.
