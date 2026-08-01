# 15 — Run a resumable adaptive research job and visualize its epochs

**What to build:** Turn a canonical adaptive configuration and admitted production dataset into a durable local research job that survives browser closure, reports progress and evidence identity, and produces a return-led result with interactive price, adaptation-state, grid-epoch, transition, gate/refusal, order, fill, cycle, inventory, equity, drawdown, fee, and safety overlays.

**Blocked by:** 02 — Expand a typed Studio shell around the existing backtest; 13 — Run conservative adaptive candle simulation through the canonical core; 14 — Build the synchronized ten-symbol EUR production archive.

**Status:** resolved

- [x] The browser creates and observes a durable local job but does not own or execute it.
- [x] Restarting Studio or its browser reconnects to job progress and final evidence without rerunning completed work.
- [x] The result binds exact code, configuration, dataset, venue-rule, fee, execution-model, schema, and seed identities.
- [x] Net return leads the result while correctness, accounting, risk, data, and replay gates remain separately visible and non-compensating.
- [x] The trade visualization supports drill-down from a fill/cycle/safety event to its causal evidence.
- [x] The grid adaptation view shows the past-only observation identity, state, active/proposed epoch, transition timeline, gate/refusal reasons, and resulting posture without implementing decisions in the browser.
- [x] Studio states plainly that the inventory grid is net-long base exposure and that the `250 USDT` Azure MVP is a validation/learning vehicle rather than infrastructure-net-profitable operation.
- [x] Cancellation and failure leave an explicit resumable or terminal job state without corrupting prior results.

## Answer

Investigated first (this ticket was suspected to already be substantially built via the Ticket 41 durable-job work) and confirmed the backend/domain side was already essentially complete:

- A distinct, durable "adaptive research job" boundary already exists, separate from Ticket 41's Experiments job: `ResearchJob`/`ResearchJobRequest`/`ResearchJobResult` (`gridlab-studio/backend/schemas.py:243-315`), backed by the same `SqliteStudioRunStore` (`gridlab-studio/backend/studio_runs.py`), with `POST/GET /api/studio/research/jobs`, `GET /api/studio/research/jobs/{id}`, and `POST .../cancel` (`gridlab-studio/backend/app.py:1081-1130`).
- Backend-side restart resume already worked: `resume_local_research_jobs()` (`app.py:108-121`) re-launches any `QUEUED`/`RUNNING`/`RESUMABLE` research job in a background thread on service startup, exactly like it does for Experiments and archive-sync jobs.
- Exact identity binding (`code`, `configuration`, `dataset`, `venue_rules`, `fees`, `execution_model`, `schema`, `seed`, `job`) is already produced by `identity_for()` (`gridlab-studio/backend/research_jobs.py`) and displayed in `ResearchJobCard` (`App.tsx`).
- Net-return-led results with separately visible, non-compensating gates, an inventory/capital-boundary note ("allocation-owned net-long base exposure" / "250 USDT Azure MVP is a validation/learning vehicle"), and a causal-evidence overlay browser (click a fill/cycle/safety event → see its `causal_event_ids`) were already implemented in `ResearchJobCard` and already covered end-to-end by `tests/browser/ticket-15-resumable-research.spec.ts`, which was passing before this change.

The one genuine, verified gap was acceptance criterion 2 ("restarting Studio **or its browser** reconnects to job progress ... without rerunning completed work"): the backend already resumes execution correctly on service restart, but the frontend only fetched the research-job list **once on mount** (`research.getResearchJobs?.()` in the initial `useEffect`) and never polled it again. A research job that was still `RUNNING`/`QUEUED`/`RESUMABLE` at the moment the browser tab loaded or was refreshed would show a stale, frozen progress bar/status forever — the operator would have to manually click "Start adaptive research job" (creating a *new* job) to see anything move, which is exactly the "rerunning completed/in-progress work" the criterion prohibits. (The existing `startAdaptiveResearch()` function already polled correctly for a job it *created in the same session*, via its own inline loop tied to the `researchJobBusy` button state — that path was unaffected and left unchanged.)

Fix (`gridlab-studio/frontend-typed/src/App.tsx`): added an `activeResearchJob()` helper mirroring `activeExperimentsJob()`, and a new `useEffect` (keyed on a stable `activeResearchJobIds` string derived from the current `researchJobs` list) that, for every research job that is active when the list is fetched — whether created moments ago or already in flight from before the page loaded — polls `research.getResearchJob(jobId)` every 250ms and merges each update into `researchJobs` state until that job reaches a terminal status. This runs independently of `startAdaptiveResearch()`'s own creation-time loop and requires no backend or contract changes.

A new regression test was added to `App.test.tsx` ("reconnects to an in-progress adaptive research job's live progress after mount, without restarting it"): it seeds `getResearchJobs` with an already-`RUNNING` job, mocks `getResearchJob` to return a `COMPLETED` result, navigates to "Research jobs" without touching the "Start adaptive research job" button, and asserts the card's status text updates from `RUNNING · SIMULATING` to `COMPLETED · SEALED` on its own, while `createResearchJob` is never called.

Verification: `pnpm run typecheck` (pass), `pnpm run test` (22/22 pass, including the new reconnect test), `pnpm run build` (pass), `pnpm run test:browser` (10/10 executed specs pass, including the pre-existing `ticket-15-resumable-research.spec.ts`, 1 pre-existing skip) — all via the vendored `.tools/node-v24.14.0-win-x64` + `.tools/pnpm-portable.cmd` toolchain. No backend/contract changes were made.
