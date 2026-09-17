# Grid Studio V2 — Deep Implementation and Readiness Audit Prompt

## Mission

Perform an independent, evidence-driven deep audit of the current Grid Studio V2
implementation in this repository. Establish what is genuinely implemented and
working, what is only partially implemented, what is intentionally deferred, what
is broken or misleading, and what is not implemented yet. Evaluate the complete
user workflow and the backend/domain integrity behind it, not merely the existence
of React components, API routes, schemas, or green shape-only tests.

This is an audit and readiness assessment. Do not implement fixes, refactor code,
commit changes, merge branches, deploy anything, connect to live trading, or imply
that backtests prove profitability unless the user explicitly authorizes a later
implementation phase. Preserve all existing user changes. The only expected
repository write is the audit report and, if useful, bounded raw test logs under
`.scratch/`.

## Repository and product context

Work from:

```text
C:\Users\W4TV5V8\PROJECTS\Codex\backtester
```

The product is a Binance Spot grid-trading system. Its canonical boundaries are:

- `gridlab/` — venue-independent engine, exact accounting, strategy, replay,
  research evidence, regime-aware behavior, and result models.
- `gridlab-studio/backend/` — authoritative FastAPI application, typed contracts,
  project/data/configuration/search/job/result/evidence services, durable stores,
  production archive, identities, and admission decisions.
- `gridlab-studio/frontend-research-v2/` — the independently built Research
  Studio V2 frontend.
- `gridlab-studio/frontend-research-v2-dist/` — V2 build output served by the
  backend.
- `gridlab-studio/frontend-typed/` — Classic Studio, still served at `/studio/`.
  It is not automatically the same product as V2 and must not be counted as V2
  functionality unless V2 actually reaches it through an explicit supported
  boundary.
- `gridlab-studio/tests/`, `gridlab/tests/`, and the V2 Vitest/Playwright tests —
  verification evidence.
- `.scratch/grid-trading-mvp-implementation/` — ticket map, implementation
  specifications, and the V2 UI contract.
- `analysis-reports/` — historical audits and qualification evidence.

The current checkout may have advanced beyond the ticket map. At audit start,
verify the actual branch, commit, worktree state, recent merges, and served build.
Do not assume that a ticket marked `resolved`, a commit message, an old audit, or
an agent summary proves the current behavior.

Use the repository's canonical vocabulary: `base asset`, `quote asset`, `base
holdings`, `grid inventory`, `grid allocation`, `run`, `grid plan epoch`, `paired
rung sell`, and `terminal disposal`. Avoid silently replacing these with vague
terms such as “cash”, “position”, or “take profit”.

## Non-negotiable audit principles

1. Trace claims to real code paths, real API calls, real persisted records, and
   behavior-level tests.
2. Distinguish “implemented in source” from “reachable through the V2 UI”,
   “served in the current build”, “backed by the authoritative backend”, and
   “proved by tests”.
3. Treat frontend code as presentation and orchestration only. It must not invent
   dataset availability, recalculate financial metrics, assign evidence identity,
   grant eligibility, or create runtime authority.
4. Treat the backend/domain layer as authoritative for calculations, dataset
   identity, quality, readiness, ranges, replay, jobs, evidence, provenance,
   candidate selection, and gates.
5. Treat every backtest as research evidence, never as a profitability guarantee
   or permission to trade real funds.
6. Prefer fail-closed behavior. A missing, stale, contradictory, malformed,
   unverified, or non-executed result must not appear eligible merely because it
   has a plausible shape or positive number.
7. Do not confuse a genuinely empty regime cell with missing computation. Check
   `provenance.computed` separately from regime/calendar coverage gates.
8. Do not confuse the five-symbol research panel with the ten-symbol production
   archive catalogue. Verify the exact symbol sets and identities in code.
9. Never trust cached test output or another agent's claimed test result. Re-run
   the smallest relevant command yourself and record the exact result.
10. If an assertion cannot be proven from the checkout or a bounded live local
    workflow, label it `UNKNOWN` or `UNVERIFIED`; do not fill the gap with an
    assumption.

## Phase 0 — Establish the audit baseline

Before interpreting implementation status:

1. Read `AGENTS.md`, `CONTEXT-MAP.md`, `MISSION.md`, `README.md`, the linked
   operator-studio and trading-engine context documents, and relevant ADRs.
2. Read the complete V2 UI contract:
   `.scratch/grid-trading-mvp-implementation/research-studio-v2-ui-contract.md`.
3. Read the implementation map and the complete specifications/answers for the
   V2-related tickets, including Tickets 52–61 and corrective/dependency tickets
   62–89. Resolve each ticket's current state from both its file and Git history.
4. Read the latest applicable historical reports, especially:
   - `analysis-reports/studio-backend-frontend-audit.md`
   - `analysis-reports/research-workflow-audit.md`
   - `analysis-reports/research-capacity-qualification.md`
   - `analysis-reports/canonical-capability-audit.md`
5. Run and record:

   ```powershell
   git status --short
   git branch --show-current
   git log -20 --oneline --decorate
   git diff --stat
   ```

6. Identify generated files and build outputs. Check whether the OpenAPI source,
   `openapi.json`, generated `schema.d.ts`, and served V2 dist are synchronized.
7. Exclude `.studio/`, temporary test directories, caches, and inaccessible
   archive blobs from broad searches unless a specific data-integrity check needs
   them. Avoid treating PowerShell profile warnings or permission noise as product
   failures.

Produce a short baseline table containing: checkout identity, worktree state,
V2 source path, V2 served path, backend entry point, frontend/backend contract
generation path, and any baseline inconsistency found.

## Phase 1 — Build an implementation inventory

Create a source-to-behavior inventory for every V2 capability. For each item,
record:

- ticket/spec requirement;
- frontend source files and route/component entry points;
- backend route/service/store/model files;
- persisted identity or artifact involved;
- tests that exercise it;
- whether the test is unit, contract, integration, or real-browser behavior;
- whether the capability is reachable from `/research-v2/` in the current build;
- actual status: `WORKING`, `PARTIAL`, `PLACEHOLDER`, `BROKEN`, `DEFERRED`,
  `NOT IMPLEMENTED`, or `UNKNOWN`;
- evidence and confidence.

At minimum inventory these V2 areas:

1. Product shell, project landing, project creation/editing, project selection,
   deep links, hash routing, refresh/reopen, connection state, and Classic/V2
   separation.
2. Data workspace: project-scoped catalogue, symbol selection, qualified
   inventory, readiness, analysis range versus strict replay range, acquisition,
   cancellation, progress, provenance, checksum/identity behavior, stale draft
   handling, and atomic data binding.
3. Research configuration: the complete backend-validated configuration
   catalogue, Guided versus Advanced mode, conditional disclosure, inactive
   fields, validation, effective configuration review, project/data binding,
   immutable configuration identity, and preview/replay parity.
4. Benchmarks: backend-owned benchmark definitions, project scoping, immutable
   benchmark identity, stored artifact reuse, acquisition/execution lifecycle,
   economic comparability, buy-and-hold acquisition cost evidence, and refusal of
   missing, pending, incomplete, stale, or ineligible benchmark artifacts.
5. Search and execution: selected configuration runs, parameter families, search
   domain identity, static feasibility rejection, trial execution/reuse, exact
   execution identity, process-parallel limits, one-heavy-job admission, bounded
   concurrency, cancellation, lease/heartbeat/progress state, restart/resume,
   retry, failure sealing, and terminal-state ownership.
6. Results: catalogue loading, filtering/sorting, selected result identity,
   lazy section loading, artifact reachability/integrity, overview, grid and
   trades, performance, regimes/adaptation, robustness, evidence/audit, compare,
   deep links, refresh, cache behavior, and protection against stale or
   contradictory artifacts.
7. Candidate and decision handoff: eligibility, hard gates, provenance,
   candidate ranking, selected/finalist projection, decision recording, review
   traceability, holdout/paper boundary, and any deliberate non-implementation.
8. Adaptive/regime-aware Grid Lab integration where V2 exposes it: all fields,
   range policies, lookback/ATR sharing, regime classifier, transition gates,
   guarded epoch transitions, late fills, cancellation, cooldown clocks, and
   preview/replay consistency.

## Phase 2 — Verify the end-to-end user journey

Exercise the real workflow in the current local environment, using a safe
fixture or existing local archive and no external exchange credentials:

```text
create project
→ open project
→ refresh and reopen it
→ bind data
→ configure strategy
→ review effective inputs and identities
→ bind/select benchmarks
→ create or resume a research/search job
→ observe progress
→ cancel or let it complete
→ inspect Results catalogue
→ open an exact result and each material section
→ compare/inspect robustness and audit evidence
→ determine whether candidate/decision handoff is actually reachable
```

Check both happy paths and refusal paths:

- no project, invalid project, stale project revision;
- offline backend and reconnect;
- missing, pending, incomplete, or symbol-mismatched data;
- analysis range accepted but strict replay range rejected;
- invalid configuration and dormant conditional fields;
- invalid benchmark or cross-project benchmark access;
- duplicate job submission and overlapping heavy jobs;
- cancel during queued, running, finalizing, and terminal states;
- worker failure, restart, stale heartbeat, and resumed job discovery;
- trial execution identity mismatch, failed trial, malformed gates, contradictory
  provenance, stale artifact, missing artifact, and corrupted artifact;
- empty result catalogue, missing section, invalid deep link, and refresh;
- candidate selection when evidence is incomplete or ineligible.

For each interaction, record the actual request/response, durable state change,
visible UI state, and whether the UI message is honest. A button that exists but
cannot complete an authoritative workflow is not “implemented”.

## Phase 3 — Audit backend and contract integrity

Trace important requests from the V2 component through the typed port/client,
OpenAPI contract, FastAPI route, service, durable store, domain engine, and back
to the rendered result. Look specifically for:

- frontend/backend schema drift or hand-maintained duplicate types;
- routes that return fixtures, placeholders, legacy embedded payloads, or
  fabricated summary fields;
- frontend recalculation of metrics, ranges, eligibility, or dataset readiness;
- project isolation failures or unscoped identifiers;
- mutable identities, weak cache keys, stale reuse, or missing source/build/
  execution identity;
- job state read from a detailed result body instead of compact lifecycle facts;
- multiple job stores where the shared `SqliteStudioRunStore` boundary applies;
- race conditions around claim, cancel, finalize, seal, restart, and ownership;
- artifact section identity, digest, length, compression, migration, and lazy
  read correctness;
- legacy compatibility paths that accidentally grant current eligibility;
- served dist that differs from source or generated contracts.

Draw a small authority map showing which layer owns each of: financial metrics,
data identity, data readiness, configuration identity, execution identity, job
lifecycle, result artifacts, provenance, gate outcomes, ranking, and candidate
eligibility.

## Phase 4 — Audit financial, strategy, and research semantics

Review the canonical engine and representative execution tests. Verify behavior,
not just field names, for:

- exact base/quote holdings and grid allocation;
- fees, fills, partial fills, paired rung sells, cycle accounting, and terminal
  disposal;
- allocation denominator and reset behavior across walk-forward folds;
- low-price-symbol scaling and cross-symbol panel execution;
- no look-ahead in indicators, regime classification, range construction,
  parameter selection, or holdout decisions;
- analysis versus strict replay data contracts and gaps;
- panel symbol synchronization and daily/interval coverage gates;
- regime transitions, persistence, minimum epoch age, cooldown, cancel-all,
  late-fill/reconciliation state, and guarded safety postures;
- comparison/benchmark fairness and cost basis;
- whether `provenance.computed` means real computation for every required section;
- whether positive results can be produced from failed, reused-without-proof,
  malformed, stale, or unverified evidence;
- whether the current evidence supports only research use and explicitly refuses
  Paper/Testnet/live authority where appropriate.

When testing economics, use small deterministic scenarios where the expected
result can be calculated independently. Flag implausible magnitudes, unit errors,
cross-fold compounding mistakes, symbol-specific price scaling errors, and metrics
that are merely renamed without correct underlying semantics.

## Phase 5 — Audit frontend quality, accessibility, and usability

Inspect the V2 UI at desktop and a narrow viewport, ideally with the real backend
flow. Assess:

- reading order and workflow hierarchy;
- whether the Data → Research → Results → Candidates model is understandable;
- clear distinction between draft, bound, running, completed, failed, stale,
  blocked, ineligible, and unavailable states;
- loading, empty, error, retry, cancellation, offline, and stale-revision copy;
- disabled controls and reasons for disabled controls;
- keyboard navigation, focus visibility, focus order, semantic headings,
  labels, descriptions, live announcements, status updates, and error handling;
- target sizes, responsive layout, overflow, tables/cards, and deep-link refresh;
- whether visual polish hides an authority or evidence problem;
- whether “read-only research evidence” and “live activation only in Classic
  Operations” are communicated accurately.

Use the relevant accessibility/layout/UI/writing guidance if making detailed UX
recommendations, but do not let visual review substitute for end-to-end and
domain verification.

## Phase 6 — Run proportional verification

Start with focused, directly affected tests. Expand only when evidence requires
it. Do not run the expensive complete baseline speculatively. Record exact
commands, pass/fail counts, duration where material, warnings, and whether a
failure is pre-existing or introduced by the current checkout.

Likely focused checks include:

```powershell
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket52_research_projects.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket53_data_selection.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket54_research_configuration.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket55_benchmark_registry.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket56_search.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket57_results.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket64_research_job_lifecycle.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket80_research_integrity.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket82_research_identity.py -q
\.venv\Scripts\python.exe -m pytest gridlab-studio\tests\test_ticket83_search_admissibility.py -q
```

Do not assume all example filenames exist. Discover the exact current test names
first, then run the applicable modules. Also run the affected canonical engine
tests for accounting, regime transitions, walk-forward, panel robustness, and
adaptive-grid behavior when those paths are in scope.

For V2:

```powershell
Set-Location gridlab-studio\frontend-research-v2
pnpm run typecheck
pnpm run test
pnpm run build
pnpm run test:browser
```

If Node/pnpm is not on PATH, use the repository-vendored toolchain described in
`AGENTS.md`. The browser suite must exercise the real shared backend where its
configuration says so; clearly label mocked/seeded flows as such. Use
`tools\verify.py` only if its automatically selected profile is proportionate.
Run `tools\verify_baseline.py` only if the user explicitly requests complete,
merge-ready, or release verification, or if the audit must make that specific
claim.

Tests are evidence, not the verdict. A passing schema test does not prove that a
route executed, a job persisted, an artifact was real, or a financial number was
correct. Add no tests during this audit unless the user explicitly changes the
request to ask for test implementation.

## Phase 7 — Classify findings and recommend improvements

Classify every material finding using:

- `P0 — safety/integrity blocker`: can misstate evidence, grant unsafe authority,
  corrupt holdings/accounting, cross project boundaries, or make live operation
  unsafe.
- `P1 — release/readiness blocker`: a required V2 workflow, durable lifecycle,
  identity, artifact, or contract boundary is not reliable.
- `P2 — important defect or incomplete capability`: materially harms correctness,
  reproducibility, usability, or maintainability but has a bounded workaround.
- `P3 — polish/documentation/optimization`: useful improvement without immediate
  research-integrity or workflow risk.

For each finding include:

- concise title;
- severity and affected user/workflow;
- status (`confirmed`, `suspected`, `unverified`, or `intentional deferral`);
- exact file and line references where possible;
- reproduction steps or failing test;
- expected versus actual behavior;
- why it matters;
- recommended fix direction;
- dependency/ticket that should own the work;
- confidence and evidence source.

Do not call something “missing” if it is deliberately deferred by the current
scope. Do not call something “complete” merely because its backend exists if the
V2 route cannot reach it. Do not recommend a broad rewrite when a narrow seam,
contract, or missing behavior test is sufficient.

## Required final deliverable

Write a detailed report to:

```text
analysis-reports/grid-studio-v2-deep-audit.md
```

The report must be self-contained and lead with the conclusion. Use this exact
structure:

1. `Executive verdict`
   - one-paragraph status;
   - V2 readiness: `NOT READY`, `RESEARCH-ONLY READY`, or `READY FOR NEXT
     QUALIFICATION STEP`;
   - what the verdict does and does not mean;
   - top three blockers.
2. `Audit scope and checkout identity`
   - branch, commit, worktree, dates, surfaces audited, and exclusions.
3. `Capability matrix`
   - Data, Strategy, Benchmarks, Search, Jobs, Results, Robustness/Audit,
     Candidates/Handoff, Grid Lab/adaptive behavior, Classic/V2 boundary.
4. `End-to-end workflow evidence`
   - the actual journey and refusal-path observations.
5. `Authority and architecture map`
   - frontend/backend/domain/store/artifact ownership and boundary violations.
6. `Financial and research-integrity assessment`
   - accounting, replay, look-ahead, identities, provenance, gates, comparison,
     and safety implications.
7. `Job lifecycle and operational-readiness assessment`
   - concurrency, progress, cancellation, restart, failures, capacity, and
     artifact handling.
8. `Frontend UX/accessibility/responsive assessment`
   - concrete strengths, defects, and honest state communication.
9. `Confirmed defects`
   - severity-ranked findings with evidence.
10. `Intentional deferrals and not-yet-implemented work`
    - distinguish planned/deferred from forgotten/missing.
11. `Test and verification evidence`
    - exact commands and results; clearly mark fixture, mocked, shape-only,
      real-backend, and full-scale evidence.
12. `Improvement roadmap`
    - immediate P0/P1 work, next P2 work, later P3 work, dependencies, and an
      efficient sequence of tickets or follow-up audits.
13. `Open questions and residual risks`
    - only questions that genuinely require more evidence or user direction.
14. `Audit limitations`
    - unavailable services, skipped tests, inaccessible data, timing limits, or
      claims that could not be established.

Include a compact summary table with columns:

```text
Capability | Status | Evidence | User-visible? | Backend-authoritative? | Risk
```

End with a direct answer to:

```text
What works now?
What does not work or is misleading?
What is not implemented yet?
What must be improved before the next qualification step?
What should be done first, and why?
```

Do not hide unresolved risks behind a high-level score. The report should allow a
maintainer to decide whether to continue implementation, open corrective tickets,
qualify the current workflow, or keep V2 explicitly research-only.
