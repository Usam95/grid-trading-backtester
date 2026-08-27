# 53 — Bind Data selections to Research projects

**What to build:** Let the operator acquire or inspect backend-owned market data,
select one symbol and admissible range, and bind those exact identities to the
open Research project so downstream research cannot silently use different data.
This is the first real workflow slice built **inside the Research Studio V2
frontend** established by Ticket 62 — it replaces the honest Data placeholder,
not the Classic Data workspace.

**Blocked by:** 63 — Refine the Research Studio V2 guided shell.

**Status:** resolved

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

The Classic workspace is not the interaction model for V2. It mixes archive
inventory, acquisition jobs, a separate short-range manifested-dataset path,
analysis, and automatic Experiments hand-off in one browser-owned orchestration
surface. V2 needs a simpler project-scoped flow: choose a symbol, understand
what is locally available, acquire or repair only when necessary, choose an
admissible range, and explicitly bind it to Research.

## Approved Data experience

The first screenful is a simple market-data chooser, not an archive
administration dashboard.

1. Start with `Choose symbol`. List every symbol reported by the backend and
   support filtering when the list grows. Each option shows its market and one
   backend-owned state in text: `Available locally`, `Partially downloaded`,
   `Not downloaded`, or `Blocked`.
2. Selecting a symbol immediately displays its official availability, locally
   downloaded analysis ranges, and continuous strict replay ranges. Changing a
   browser selection alone never changes project state.
3. Let the operator choose the intended use explicitly: `Analyze data` or `Use
   for strict replay`. This is a role selection, not a generic `Ready` toggle.
   Start and end controls are constrained by backend-reported ranges and expose
   the exact selected range identity.
4. If local coverage is missing or defective, show one contextual action next
   to the coverage: `Download available history` or `Repair missing data`.
   Before submission, show the backend estimate and affected partitions. While
   work runs, show backend status/progress, `Cancel download`, and reconnect to
   the same durable job after refresh or restart.
5. Keep a stable `Selection summary` visible beside the chooser on layouts
   where both remain useful. It contains symbol, interval, selected range,
   intended use, qualified readiness, and any blocking reason. On narrow
   layouts it follows the chooser in normal reading order without horizontal
   overflow or a viewport-fixed action.
6. The only project-changing action is explicit. Use `Use in Research` when a
   backend-admitted strict replay range is selected. A descriptive range instead
   offers `Analyze selected range` and explains why it cannot be used for
   executable replay. Never auto-bind because a symbol, role, or date changed.
7. Put secondary evidence under the visible disclosure `Review data quality and
   provenance`: row and partition counts, freshness, gaps, duplicates, excluded
   invalid rows, bytes, archive/dataset/partition identities, checksums, and
   findings. Exact blockers remain visible in the summary even when this detail
   is collapsed.

Use sentence case and direct, verb-first actions. Required empty and blocked
copy includes:

- `No local history for {symbol}. Download available history to inspect and use
  this symbol.`
- `This range contains gaps and can be analyzed, but it cannot be used for
  strict replay. Choose a verified range or repair the missing data.`

Use negative space and shared alignment for the main flow. Avoid a grid of
equally prominent cards, unnecessary separator lines, and dense provenance at
the entry point. Preserve the Ticket 63 light visual system and one-primary-
action hierarchy.

## Backend and typed contract work

- Add a durable backend-owned data-selection record (use the canonical domain
  name, for example `ResearchDataSelection`) instead of treating a transient
  hash as a retrievable project record. It includes selection identity,
  archive/dataset identity, symbol, interval, role (`descriptive` or
  `strict_replay`), requested start/end, range identity, partition identities,
  readiness/findings at bind time, creation time, and project/revision identity.
- Bind the record to the project atomically with `expected_revision`. Refreshing
  the project must retrieve the same selection and identities. A stale revision
  fails closed with an actionable consequence; it must not partially create or
  bind a record.
- Expose separate backend facts named equivalently to
  `analysis_readiness` and `strict_replay_readiness`. Do not expose or render an
  unqualified `Ready` state where partial data could be confused with strict
  replay admission.
- Complete the archive-acquisition lifecycle needed by this screen: cooperative
  cancelling/cancelled states, cancellation at safe partition boundaries,
  duplicate/overlapping active-request protection, reuse of the applicable
  active job, and restart/reconnect evidence. Project the result for the
  selected symbol so unrelated archive work does not block it.
- Correct the blocked descriptive-analysis response so it is valid against its
  published typed schema. Prefer a discriminated ready/blocked response; a
  genuinely nullable analysis payload is acceptable if the refusal reason and
  missing sections remain explicit.
- Constrain the descriptive-analysis profile to implemented versioned values
  rather than accepting an arbitrary string. Do not call a deterministic ID a
  durable/retrievable artifact unless the backend actually persists it.
- Remove or delegate the unused duplicate dataset-selection implementation in
  `gridlab-studio/backend/app.py`; the canonical selection path remains in the
  backend service/module boundary.
- Give Research Studio V2 a narrow project-scoped typed data port, with
  operations equivalent to `loadDataWorkspace`, `startOrReuseAcquisition`,
  `cancelAcquisition`, `analyzeRange`, and `bindDataSelection`. This port composes
  existing backend repositories/services; it does not create new browser data
  authority or a second job store.

The primary V2 flow uses the production archive (currently the declared Binance
Spot EUR symbol set at its backend-owned interval) and states that scope plainly.
The separate Classic short-range manifested-dataset acquisition flow is a
compatibility path and is not shown in this V2 screen unless the backend first
unifies its identity, inventory, and lifecycle with the production archive.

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
- Preserve first/last samples and important price/volume extrema when the
  backend downsamples descriptive charts, and report the downsampling method.

## Acceptance criteria

- [x] An operator can filter and choose a backend-listed symbol and immediately
  see official availability, local analysis ranges, strict replay ranges, and a
  qualified text state without opening an administration view.
- [x] A not-downloaded or partial symbol offers the correct contextual download
  or repair action, shows the estimate before submission, reuses an overlapping
  active job, supports cancellation, and reconnects after refresh/restart.
- [x] An operator can choose a backend-admitted strict range, explicitly attach
  it to the current project, refresh, and see the same durable selection,
  dataset, partition, range, role, and revision identities in Research.
- [x] A descriptive-only range can be analysed but cannot be admitted to an
  executable research project; the exact backend reason is visible without
  expanding provenance details.
- [x] Archive-wide problems do not incorrectly block a clean selected symbol.
- [x] Dataset/range replacement cannot mutate or relabel completed jobs and
  results; stale dependent drafts are handled explicitly.
- [x] Merely changing symbol, role, or range in the browser does not bind or
  automatically hand data to Research.
- [x] Analysis and strict replay readiness are separate backend facts and the UI
  never presents partial descriptive coverage as unqualified `Ready`.
- [x] Blocked descriptive-analysis responses validate against the generated
  typed contract and show their refusal reason without fabricated dimensions.
- [x] Acquisition progress, estimates, cancellation/reconnection, quality
  findings, bytes, and readiness remain backend facts.
- [x] Data quality and provenance are progressively disclosed, while blockers
  and the safe next action remain visible at the primary decision point.
- [x] The chooser, ranges, selection summary, disclosure, job feedback, and
  primary action are keyboard-operable and usable at desktop and 390 px without
  clipped controls or horizontal page overflow.
- [x] Tests cover clean selection, no-local-data acquisition, overlapping job
  reuse, cancellation/restart, partial descriptive data, a typed blocked
  analysis response, blocked strict replay, symbol-specific readiness, explicit
  (not automatic) binding, refresh, stale revision rollback, and stale-dependent
  work handling.

## Non-goals

- Do not add strategy parameters or execute a backtest/search.
- Do not redesign archive storage or weaken existing production-data validation.
- Do not infer readiness from fixture counts or browser calculations.
- Do not expose the Classic short-range manifested-dataset workflow as though it
  populated the production archive.
- Do not build general archive administration, deletion, retention, or storage
  policy controls in this project workflow.

## Verification and handoff

Use focused dataset API/service tests, acquisition lifecycle tests,
project-binding contract tests, affected Research Studio V2 component tests,
and real-backend V2 browser flows for acquisition/reconnection and explicit Data
binding through the Research project summary. Include desktop and 390 px browser
coverage. State whether test evidence used fixtures or admitted production data;
shape-only assertions are not evidence that readiness, acquisition, or binding
executed.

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

## Answer

Implemented the Research Studio V2 Data destination over the Shared Studio
backend. The backend now owns a durable, revision-bound
`ResearchDataSelection`; generic project updates cannot bypass verified binding,
and the atomic SQLite transaction records the exact dataset/range/partition
identities plus any dependent draft identities marked stale. Descriptive and
strict-replay readiness remain separate, selected-symbol projection avoids
archive-wide false blockers, and blocked analysis is valid against the generated
typed contract.

Archive acquisition now has transactional cross-process reuse/overlap
protection, one authoritative writer, cooperative cancelling/cancelled states,
and a terminal-state invariant that prevents a racing worker from erasing a
cancel. The engine stops scheduling new partitions after cancellation while
preserving safely completed partitions. Downsampling preserves endpoints and
price/volume extrema and reports `time_extrema.v1`.

The V2 UI provides filtering, qualified coverage/ranges, estimates, durable job
feedback/cancellation, explicit analysis or `Use in Research`, a stable summary,
progressive provenance with checksums, exact blockers, and responsive 390 px
behaviour. Browsing never binds automatically.

Evidence: focused backend/data-analysis tests `25 passed`; V2 Vitest `33 passed`;
V2 typecheck and build passed; archive cancellation/failure tests `3 passed`;
real-backend Playwright `6 passed`, including explicit bind/refresh persistence
and 390 px overflow. Backend archive and analysis evidence uses the repository's
admitted production-archive fixture; browser acquisition rendering/cancellation
is component-tested while backend lifecycle execution is route/engine-tested.
Known pre-existing warnings are the two Pydantic `schema` shadow warnings,
FastAPI `on_event` deprecation, and Starlette TestClient deprecation.
