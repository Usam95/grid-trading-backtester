# Agent instructions for the Backtester repository

This file is the first onboarding document for external coding agents (Codex,
Claude Code, Copilot, or similar). Read it before changing files. The repository
is a personal grid-trading system: backtests and research are evidence-producing
workflows, not proof of profitability and not permission to trade real funds.

## Project purpose and boundaries

The system is a Binance Spot grid-trading project with a venue-independent
strategy/research engine and a typed FastAPI/React operator Studio.

The MVP deliberately starts with:

- Spot trading, one active grid, and one symbol.
- Exact base/quote inventory accounting, fees, fills, grid cycles, and safety
  states.
- Historical candle/trade research and deterministic replay.
- A separate online-runtime track using a fake venue before Paper, Testnet, or
  live operation.

Out of scope unless a ticket explicitly changes the boundary: futures, options,
leverage, borrowing, shorting, multi-strategy portfolio allocation, and any
assumption that a backtest guarantees future profit.

Use the canonical vocabulary in the domain documents. In particular, say
`base asset`, `quote asset`, `base holdings`, `grid inventory`, `grid allocation`,
`run`, `grid plan epoch`, `paired rung sell`, and `terminal disposal`; do not
silently substitute ambiguous terms such as “cash”, “position”, or “take
profit”.

## Repository orientation

Important paths:

- `gridlab/` — canonical venue-independent engine, domain models, execution,
  research evidence, metrics, and result models.
- `gridlab-studio/backend/` — FastAPI application, typed schemas, dataset/archive
  contracts, durable jobs, research services, and Studio orchestration.
- `gridlab-studio/frontend-research-v2/` — current Research Studio frontend
  (Data, Research, Results, Candidates), served at `/research-v2/`.
- `gridlab-studio/frontend-typed/` — typed Operations Studio, served at
  `/studio/`, with its API port, generated contracts, and frontend tests.
- `gridlab-studio/tests/` — backend and API contract tests.
- `gridlab/tests/` — canonical engine and research tests.
- Each frontend's `tests/browser/` — browser contracts and backend workflow
  tests; use the configuration belonging to the affected frontend.
- `tools/` — baseline, version, architecture, quality, frontend, and Studio
  verification helpers.
- `.scratch/grid-trading-mvp-implementation/` — local ticket map and numbered
  implementation specifications.
- `analysis-reports/` — research/audit reports; preserve historical findings.
- `analysis/` — research specifications and supporting analysis.
- `docs/domain/` — context-specific vocabulary and decisions.
- The old `backtester_old`, `grid-backtest-core`, and `grid-backtest-saas`
  repositories were removed from the workspace on 2026-12-04, including their
  nested histories and local data. Historical reports may retain path citations;
  treat them as records of past audits, not available source trees.

The root `README.md`, `MISSION.md`, `CONTEXT-MAP.md`, and
`docs/agents/{issue-tracker,triage-labels,domain}.md` are also part of the
project contract.

## Domain and architecture rules

Before exploring a context, read `CONTEXT-MAP.md`, every linked context relevant
to the task, and applicable ADRs in `docs/adr/`.

The backend/domain layer is authoritative for calculations, dataset identity,
quality, readiness, ranges, replay, jobs, evidence, and gate outcomes. The
browser renders typed backend results; it must not recalculate financial metrics,
invent dataset availability, or grant Paper/Testnet/live authority.

Data and Experiments are two views of one backend-owned production archive:

- Descriptive Data analysis may use checksum-valid official candles and report
  gaps or excluded malformed rows explicitly.
- Strict replay requires a continuous backend-owned verified range with no
  disqualifying findings.
- Archive-wide pending/blocked status must not incorrectly block a clean symbol.
- Actual admitted bytes and estimated pending/download/storage bytes are
  separate facts.

Durable research/Experiments jobs must remain resumable, identity-bound,
cancellable, restart-safe, and bounded. Do not create a second job store when
the existing `SqliteStudioRunStore` boundary is applicable. Legacy blocking
backtest endpoints may remain only as compatibility wrappers over the canonical
execution path.

Research evidence must be computed from real declared inputs. Shape-only tests
are insufficient: a test should prove that materially different configurations
produce materially different evidence where the domain requires it.

## Current project state (2026-12-05)

This is an onboarding snapshot, not an assertion that the current source has
passed complete verification. Check the current issue map, ticket status and
latest Answer, Git history, and source before recommending or claiming work.
Historical audits, including `analysis-reports/research-workflow-audit.md`,
preserve findings at their recorded revision; later fixes can supersede them.

- Tickets 46 and 21 are resolved. Backend-owned panel resolution and durable
  panel jobs exist; the isolated fake online runtime also exists. Neither is
  pending initial implementation.
- Ticket 17 is recorded as resolved after Ticket 49 supplied computed panel
  evidence. Computed evidence does not mean that robustness gates passed: the
  recorded default-strategy evaluation included failing economic gates. Read
  subsequent accounting, selection, and calendar corrections before reusing
  historical conclusions. Preserve the Ticket 16/44 allocation-denominator
  contract rather than treating an old result as current qualification.
- Main includes later research work through Tickets 112–118, including venue
  quantization, fold-local selection integrity, holdout exposure protection,
  archive readiness, exact canonical order decisions, and calendar versioning.
  Ticket 118 supersedes the historical 60-month calendar for new production
  evidence: 44 source months comprise 34 development months (22 initial training
  months plus four 3-month tests) and a 10-month reserved interval. Historical
  artifacts retain their original identities and calendars.
- Ticket 61 is closed and merged. Research Studio V2 is the current Research
  frontend; Operations remains in the typed Studio. Classic Research, vanilla
  Studio, and `/api/studio/legacy/*` lookup routes were removed. The closure
  records a user waiver of Classic parity and incomplete complete-gate and
  capacity verification; do not describe it as a fully qualified migration.
- Fresh Search remains blocked by the fail-closed capacity guard because its
  qualification report predates engine changes. Do not reuse the old 512-trial
  envelope as current qualification or bypass the guard. Ticket 61 records the
  user's workload restriction; restoring Search needs a separately approved,
  truthful qualification approach.
- Correctness remediation Tickets 119–126 are now recorded. In particular,
  Ticket 119 (Spot exit overselling) is `ready-for-human` and blocked by 123;
  Tickets 120 (short Spot bootstrap rejection) and 121 (optimistic resting-fill
  delivery) are `ready-for-agent`. Recheck statuses and dependencies before
  selecting work; ticket creation is not evidence that a defect is fixed.

Important distinctions:

- `research/panel_constants.py` owns the **five**-symbol EUR research panel,
  with **four** required qualifiers. The production archive universe and the
  calendar-specific source-eligibility set are separate concepts; Ticket 118's
  nine-symbol archive coverage set does not redefine the research panel.
- `provenance.computed` means every required section was derived from real
  execution, not that every regime cell is populated or every economic gate
  passed. Calendar coverage and candidate eligibility are separate gates.
- Research completion, candidate preparation, and fake-runtime verification do
  not grant Paper, Testnet, or live trading authority.

## Ticket workflow

Issues live as local Markdown files under `.scratch/`. See
`docs/agents/issue-tracker.md` for status, blocking edges, map, claim, and
resolve conventions.

When implementing a ticket:

1. Read the complete ticket, its `Blocked by` edges, the map, relevant domain
   contexts, and applicable audit/spec documents.
2. If the task is ticket implementation, rename the current task to
   `Ticket NN — Title`, preserving the ticket number and title exactly, before
   editing code.
3. Implement only the named ticket. Do not opportunistically start later-ticket
   scope or silently weaken acceptance criteria.
4. Prefer test-first work at a clear seam. Add regression tests that fail before
   the fix, not only schema/shape assertions.
5. Update the ticket's acceptance state and append an evidence-backed `Answer`
   only after implementation and verification.
6. Review the final diff for unrelated changes and preserve existing user work.

Use the default triage labels from `docs/agents/triage-labels.md`:
`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, and
`wontfix`.

Ticket numbers are globally allocated across this repository and
`backtester-azure-infra`. Follow the inventory and reservation procedure in
`docs/agents/issue-tracker.md` before allocating a number; do not choose one from
this checkout alone.

## Branch and worktree policy

`main` is the canonical baseline and representative branch for the system. The
former `codex/regime-aware-research-studio-migration` integration branch is
closed; do not use it as a base or merge target.

For each ticket implementation, start from the current `main` tip after its
blockers are resolved. Create a dedicated `codex/ticket-NN-*` feature branch and
worktree. Do not implement directly on `main`. Complete focused verification
and review, then merge the feature branch back into `main` from the main
worktree.

When a ticket or map exists only as untracked Markdown in another worktree,
ensure the relevant issue file is available in the feature worktree without
overwriting or carrying unrelated user changes.

## Verification commands

Verification must be proportional to the change. Token, compute, and elapsed-time
efficiency are project constraints, not optional conveniences.

- During implementation, run only the smallest directly affected test module or
  behavior seam. Do not repeatedly run broad suites after every edit.
- Prefer one focused red/green loop and one final focused regression run. Do not
  rerun a passing command unless relevant code changed afterward.
- Run frontend unit tests only for affected components. Run Playwright only when
  browser interaction, routing, accessibility, responsive layout, or a real
  frontend/backend workflow changed.
- Run backend or engine suites only for the packages and contracts changed. Do
  not run unrelated research, production-archive, or browser suites merely
  because they exist.
- If a broad gate fails, rerun the failing component in isolation after the fix;
  do not restart an expensive all-in-one gate unless an actual release decision
  requires a single clean run.
- A normal local commit does not by itself require the historical complete gate.
  Run `verify_baseline.py` only when the user explicitly asks for complete,
  merge-ready, release, or baseline verification, or when a named ticket's
  acceptance criteria explicitly require it.

At the final implementation checkpoint, the situation-aware verifier may be run
once from the repository root when its selected profile is proportionate to the
changed paths:

```powershell
.\.venv\Scripts\python.exe tools\verify.py
```

Its default `auto` profile inspects the working-tree paths, selects the
narrowest safe `docs`, `frontend`, `fast`, or `research-integrity` pipeline,
and prints the selection and reasons. Run the directly affected test module as
well. Prefer the directly affected test when `auto` would select a materially
broader research pipeline than the task needs. The bounded `fast` profile is a
smoke result, not complete verification.
See `docs/testing/verification-strategy.md` for routing, explicit profile
commands, evidence meaning, advisory budgets, and interpretation rules.

Only when complete merge or release verification was explicitly requested, run
the historical complete gate:

```powershell
python tools/verify_baseline.py
```

The complete gate checks the lock, dependencies, version/architecture
contracts, quality and branch-coverage baselines, all Python suites, full typed
frontend verification, and Playwright. It is intentionally expensive: do not run
it speculatively, more than once for the same unchanged tree, or merely to create
a local commit. Never describe an `auto`, `fast`, or `research-integrity` pass as
a complete-gate pass. If the frontend verifier
cannot find Node/pnpm on PATH, use the vendored toolchain:

```powershell
$env:Path='C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\node-v24.14.0-win-x64;'+$env:Path
# Select the affected frontend; use frontend-typed for Operations changes.
Push-Location 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\gridlab-studio\frontend-research-v2'
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\pnpm-portable.cmd' run typecheck
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\pnpm-portable.cmd' run test
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\pnpm-portable.cmd' run build
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\pnpm-portable.cmd' run test:browser
Pop-Location
```

Choose only the checks required by the change; the command list is not a
requirement to run all four. `tools/verify_frontend.py` covers both frontend
surfaces when shared frontend verification is required.

Run focused tests during development, for example:

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket40_dataset_analysis.py -q
.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket41_experiments_jobs.py -q
.\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket16_walk_forward.py -q
```

Browser tests that need the real backend require the Studio backend running on
`127.0.0.1:8000` according to the frontend Playwright configuration.

Do not treat a passing schema-only test as proof that a route executed or that
an evidence number is computed. Add route-level and behavior/property tests for
critical paths.

## Token-efficient delegation and communication

- Use the cheapest capable model for bounded exploration, mechanical edits,
  focused test additions, formatting, contract generation, and read-only review.
- Keep the stronger coordinator model responsible for architecture, financial
  semantics, provenance/identity decisions, integration, and final acceptance.
- Escalate delegated work to a stronger model only when the cheaper model is
  blocked, returns an inadequate result, or the task requires high-risk domain
  judgment. Do not use premium models by default for routine work.
- Delegate only independent, non-overlapping tasks whose saved work exceeds the
  orchestration overhead. Do trivial or tightly coupled edits directly.
- Give workers narrow file ownership, explicit acceptance criteria, and one
  focused verification command. Do not ask every worker to run repository-wide
  verification.
- Keep user updates sparse: announce the action, report a material blocker or
  decision, and provide the final result. Do not narrate every poll, wait, test
  dot, or unchanged status snapshot.
- Summaries should lead with outcome, changed files, exact focused tests, and
  remaining risks. Avoid repeating the same context across updates.

## Git, identity, and safety

- Use `usam.sersultanov@gmail.com` as the only author and committer email for
  every commit created anywhere under this workspace.
- Before committing, verify both `git var GIT_AUTHOR_IDENT` and
  `git var GIT_COMMITTER_IDENT` report that email.
- Never use, copy, infer, or fall back to a corporate email in commits, patches,
  generated metadata, documentation, examples, release artifacts, or config.
- Do not bypass the identity hook with `--no-verify`.
- Existing legacy history is read-only unless the user explicitly authorizes a
  history rewrite.
- Check `git status --short` before editing. Existing changes belong to the user;
  preserve them and do not reset, clean, checkout, or overwrite them.
- Use `apply_patch` for local edits. Avoid destructive filesystem or Git
  commands. Do not delete datasets, `.studio` state, generated artifacts, or
  user changes merely to make tests pass.
- Do not commit generated frontend output unless the named ticket or repository
  convention requires it; inspect the existing diff and follow the project’s
  established generated-contract/build policy.

## Completion handoff

A good handoff states: what changed, what did not change, exact files touched,
tests/commands run and their results, known warnings, unresolved risks, and the
next unblocked ticket. If a claim is based only on a fixture, mock, or shape-only
test, say so explicitly.
