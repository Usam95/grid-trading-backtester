# 58 — Add the interactive grid and trade evidence explorer

**What to build:** Connect the approved visual-analysis design to real backend
evidence so the operator can zoom, pan, inspect, and understand where the grid,
orders, fills, paired cycles, adaptation transitions, inventory, and performance
changed for one selected result.

**Blocked by:** 57 — Consolidate completed work in Results.

**Ticket 112 integration:** the canonical paired-price correction is
integrated at `095d9c8f7108b1c950557599f0376d97901f5e64` and no longer blocks
Ticket 58. Ticket 58 owns truthful presentation of
computed cycles and unavailable states, including
`unbound_paired_order_obligation` and `partial_grid_fills_are_not_supported`.
Visualization work may proceed after Ticket 57.

**Status:** resolved

## Frontend target (Research Studio V2)

Implement the `Grid & trades` section of the selected-result workspace in
`frontend-research-v2`. Follow `research-studio-v2-ui-contract.md`; preserve the
shared Results context and exact result deep link. The explorer is an analytical
evidence view, not a trading chart or control surface, and must not be added to
Classic as a second implementation.

## Current problem

Numerical summaries are insufficient for the operator to develop confidence in
the strategy behaviour. Existing result tables and simple charts do not provide
one synchronized, evidence-linked view of price, grid plan epochs, trades, and
causal events. The visual sketch is illustrative and must now be backed by
canonical records rather than reconstructed browser guesses.

The current V2 section cache is also under-scoped. `ResultsWorkspace.tsx`
builds `selectionKey` from job/result identifiers at lines 78–82 and the
section cache key from that value plus the section at lines 169–170, without
including the Research project identity. Project navigation does not guarantee
a remount. A repeated/imported identifier in another project can therefore
display a section cached under the prior project. The Results port guard at
`src/research/port.ts:224-229` also omits the detail-section method that this
workspace calls. These are part of this ticket's selected-result contract, not
a separate migration feature.

## Required behaviour

- Add a typed backend chart/evidence contract for a selected immutable result.
  It supplies downsampled candles/volume plus exact event references for grid plan
  epochs, rung prices, managed orders, partial and complete fills, fees, paired
  rung cycles, terminal disposal, inventory/accounting checkpoints, adaptation
  states/transitions, and material safety events where available.
- Preserve source identities and event/ledger references. Downsampling may reduce
  market-series points but must not erase material execution or safety events.
- Render candlesticks or an equally faithful price series, grid rungs by epoch,
  buy/sell fill markers, paired-cycle connectors, regime/adaptation bands,
  volume, crosshair, tooltips, wheel/pinch zoom, drag pan, range presets, reset,
  and independently toggleable layers.
- Selecting a marker or table row highlights both and opens an evidence inspector
  with time, side, price, base quantity, quote amount, fee asset/amount, order and
  rung identities, epoch, adaptation state, paired obligation/result, and a
  plain-language explanation derived from backend reason codes.
- Render actual partial-fill records and backend paired-cycle availability and
  unavailable reasons. Distinguish a computed zero cycle count from unavailable
  cycle evidence; do not reconstruct cycle completion in the browser.
- At wider ranges, aggregate visual clutter without losing exact drill-down.
  Disclose aggregation and allow expansion. Never invent a trade marker from an
  equity curve or candle crossing.
- Link price, volume, equity/P&L/drawdown, inventory, and event views by time range
  where those backend series exist.
- Scope every selected-result and section-cache entry by project plus immutable
  job/result identity, and reject or clear entries whose project does not match.
- Require the detail-section capability in the Results port guard before the
  selected-result workspace is mounted.
- Ensure keyboard operation, non-colour distinctions, accessible event details,
  responsive layout, and reduced-motion compatibility.

## Acceptance criteria

- [x] The explorer displays real result candles, grid plan epochs, and canonical
  fills and proves each marker resolves to exact backend evidence.
- [x] Zoom, pan, presets, layer toggles, crosshair, table/chart selection, and
  evidence inspection work on desktop and narrow viewports.
- [x] Partial fills, multiple fills in one candle, fees in non-quote assets,
  epoch changes, cancelled orders, terminal disposal, and safety events are
  represented without misleading reconstruction.
- [x] Partial grid fills remain visible with their actual fill details when
  paired-cycle evidence reports partial_grid_fills_are_not_supported.
- [x] A computed zero cycle count and unavailable paired-cycle evidence have
  distinct backend-derived presentation states; no cycle is inferred from trade
  markers or candle crossings.
- [x] Market downsampling retains all material execution/event references and
  clearly reports source versus returned point counts.
- [x] A missing evidence dimension is shown as unavailable, not synthesized.
- [x] Navigating between two projects with repeated job/result identifiers cannot
  render a section cached for the other project, and an incomplete Results port
  is rejected before a detail request.
- [x] Performance remains usable on a full-history result under a declared point
  and event budget.
- [x] Backend contract/property tests, frontend interaction/accessibility tests,
  and a real-backend browser workflow cover zoom and event drill-down.

## Non-goals

- Do not turn this into an order-entry or strategy-control chart.
- Do not put TradingView, venue, or database authority in the browser.
- Do not visualize multiple candidates as overlapping trade-marker clouds.

## Verification and handoff

Verify event-to-ledger identity, downsampling invariants, edge-case fills, and
large-result performance. Capture browser evidence at desktop and narrow widths
and state whether the tested result is synthetic, fixture-backed, or produced by
the canonical engine.

The primary agent owns evidence identity, execution/accounting semantics,
downsampling invariants, interaction quality, integration, review, and final
acceptance. It may use GPT-5.4 mini or another cheaper capable worker for bounded
chart interaction, accessibility, or focused test tasks, but must review the
complete diff and personally verify every acceptance criterion.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 57 merged
- Feature branch: `codex/ticket-58-grid-trade-explorer`
- Required commit message: `feat(studio): add grid trade evidence explorer`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-58-grid-trade-explorer
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. If Ticket 59 landed concurrently,
merge the updated integration branch into this feature branch and rerun affected
tests before integration. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-58-grid-trade-explorer
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. This ticket does not independently unblock Ticket 61: report
the current frontier as Ticket 59 or 60, and keep Ticket 61 blocked until every
Ticket 53–60 is merged.

## Answer (2026-11-29, branch `codex/ticket-58-grid-trade-explorer`, not merged)

Status: **open**. Implemented and verified against the criteria above that are checked. Unchecked criteria are not met:

- Epoch changes, cancelled managed orders, and a canonical non-quote fee asset are not produced by any canonical run exercised here. They are covered only by synthetic records (`gridlab-studio/frontend-research-v2/src/test/gridTradeFixture.ts`) and the synthetic terminal-disposal case in `gridlab-studio/tests/test_ticket58_grid_trade_evidence.py`. The allocation projection hard-codes the fee asset to the quote asset (`gridlab/src/gridlab/engine/projection_accounting.py`, `filled_order`), so a non-quote fee is not provable from the current engine.
- Full-history performance under a declared budget was not measured; no production archive exists in this checkout (`.studio/production-archive` is absent).
- Pan, crosshair, and layer toggles are verified in unit/component tests only, not in the browser.

Canonical trace: `grid_and_trades` now carries a typed `GridTradeSectionPayload` (computed or explicit unavailable per dimension) built by `gridlab-studio/backend/research_grid_trade_evidence.py` from `BacktestEngine` events, fills, and the allocation projection. Sampling retains event-bearing, first, last, and epoch-boundary bars exactly and reports source, retained, exact, aggregate, and anchor counts. Legacy artifacts return `legacy_artifact_without_grid_trade_trace`.

Verification (focused only):
- `python -m pytest gridlab-studio/tests/test_ticket58_grid_trade_evidence.py gridlab-studio/tests/test_ticket57_results_workspace.py`: 23 passed (synthetic in-memory canonical-engine fixtures).
- Vitest focused set (explorer, model, Results workspace, client, results): 36 passed (mocked port, fixture payload).
- `tsc -b`: clean. `ruff check`: clean on changed Python files.
- Playwright `tests/browser/ticket-58-grid-trades.spec.ts`: 2 passed against the real backend on a canonical-engine seed (`tests/seed-ticket58-grid-trades.py`, synthetic candles, not production evidence): desktop zoom, presets, keyboard zoom, marker/table/inspector selection; 390 px no horizontal overflow and inspector drill-down.

Repository pre-existing defect fixed on the path: `research_results.py` called `_compact_mapping` without importing it, which broke every selected search result (Ticket 57 tests failed on the integration base).

## Answer (follow-up, 2026-11-29, branch `codex/ticket-58-grid-trade-explorer`)

Status: **still open**. Criteria 1, 2, 4, 5, 6, and 8 are now evidenced. Criteria 3 and 7 are not met (see blockers).

Changes in this follow-up:
- **Fee provenance:** the engine `Fill` records no asset, and the projection's `fee_asset` is a quote default. Fees are now a discriminated computed/unavailable union. The canonical fill is unavailable with `fee_asset_not_recorded_by_canonical_source` unless a source declares the asset (`fee_asset_recorded_by_source`). The inspector shows fee asset and fee amount separately.
- **Producer seam:** the strategy's own epoch records (`strategy.epochs`) were previously dropped for non-regime grids because they reached the trace only through the regime contract. They now reach the trace via `grid_plan_epoch_records`. Adaptation states and transitions report `not_recorded_by_canonical_source` when no regime policy ran.
- **Exact range:** exact source bars are persisted inside the immutable `grid_and_trades` partition (up to 100,000 bars). The initial section omits them. New route `…/sections/grid_and_trades/bars?start_bar&end_bar` returns at most 4,096 bars, identity-checked against the section and artifact digest. Frontend expansion validates project, job, ordinal, result, artifact, and trace identity, and requires contiguous bars before display. Late responses are discarded.

Scenario and evidence path: a canonical non-regime `GridStrategy` (`RollingRange`, `DriftRecenter(0.1)`, 6 levels) over 5,000 deterministic synthetic bars produces 8 epochs, 21 cancelled managed orders, and 6 fills. It flows through `BacktestEngine` → projection → typed trace → immutable partition → typed route. The Playwright seed runs this scenario through the real store and route.

Verification (focused only):
- Backend `gridlab-studio/tests/test_ticket58_grid_trade_evidence.py`: 16 passed, ~4 s. Canonical engine on synthetic in-memory candles. Covers the fee union, recenter epochs and cancellations through the partition, one aggregate expanding to exact bars with event anchors kept, and the exact-source budget. Ruff clean.
- Vitest focused set (explorer, model, Results workspace): 31 passed, ~3 s. Mocked port and fixture payload.
- `tsc -b` clean. `vite build` passed.
- Playwright `tests/browser/ticket-58-grid-trades.spec.ts`: 2 passed, ~28 s. Real backend, one process, canonical-engine seed (synthetic, not production). Desktop covers drag pan, pointer crosshair, native wheel zoom, keyboard zoom, presets, layer toggle, aggregate expansion and collapse, cancelled-order rows, marker/table/inspector sync, and the fee-asset state. The 390 px case checks no horizontal overflow and inspector drill-down.
- Bug found by the browser run: the chart wheel handler was passive, so native wheel zoom never registered. It is now a non-passive native listener.

Measurements (100,000-bar generated trace, canonical engine, local machine):
- Declared budgets: engine plus projection ≤ 30 s; projection build ≤ 5 s; initial section JSON target ≤ 1 MiB, ceiling 2 MiB; exact bars ≤ 100,000 per artifact; ≤ 4,096 bars per request; retained points ≤ 4,096; event references ≤ 50,000; section serialization ≤ 8 MiB (existing).
- Honesty note: the 1 MiB target was set before measuring. The 2 MiB ceiling was set after the first measurement, when the target was missed.
- Results: engine run 1.08 s; projection build 0.77 s; retained points 4,025 (19 exact, 4,006 aggregate); event-anchor bars 16; engine events 61; initial section JSON 1.49 MB (target missed, under 8 MiB ceiling); exact bars 18.8 MB raw and 1.5 MB compressed per artifact.
- Frontend (jsdom, synthetic 4,096-point payload, temporary harness, deleted): render 566 ms; zoom step 477 ms. These are indicative only, not real-browser timing. Criterion 7 stays open until real-browser timing is captured.

Unmet criteria and blockers:
- **Non-quote fee asset:** the canonical engine does not record the fee asset. Closing this requires an engine change that records the asset on the fill; this is out of Ticket 58 scope.
- **Safety events:** the scenario produces no liquidation or blocked-exposure record, so safety evidence is covered only by fixtures.
- **Performance in a browser:** the initial section is above the 1 MiB target, and zoom timing in jsdom is high. Real-browser timing at 4,096 points is needed.
- **Fee provenance risk:** the projection's `fee_asset` default is still quote-denominated. It is never presented as observed, but it remains a projection assumption.

## Answer (continuation, 2026-12-03, branch `codex/ticket-58-grid-trade-explorer`)

Status: **still open and not merged**. The interrupted follow-up now stores exact
bars in 1,024-bar immutable chunks with a content-identified manifest, keeps the
initial section below 1 MiB, reads only intersecting chunks for a range, and
rejects corrupt chunks. A canonical simulated quote-denominated fee now carries
its actual source asset through the fill and projection; missing or unsupported
fee assets remain explicitly unavailable. A canonical liquidation reaches the
selected-result section route. These changes are supported by the focused
Ticket 58 backend tests, but non-quote fee accounting is not implemented.

The artifact-first 525,600-bar qualification stored 514 chunks (9,488,838
compressed bytes). A 4,096-bar cross-chunk request loaded 31,091 compressed
bytes and returned 679,075 JSON bytes in 0.075 s in a fresh backend process.
The real-backend browser case measured 730 ms to chart visibility, 386 ms for
wheel zoom, and 543 ms for exact expansion. Criterion 7 is now supported by
the declared budgets on the production publication path. See
`analysis-reports/ticket-58-full-history-performance.md` for the legacy
migration and generator-process timing limitations.

Criterion 3 remains open because the canonical simulator cannot charge a
non-quote fee asset without extending economic accounting. Legacy embedded
result migration can take over 40 s on this generated workload, but the
artifact-first publication path's first section read met the budget. Ticket 60
remains blocked until criterion 3 and the remaining acceptance review close.

## Answer (fee-accounting completion, 2026-12-03, branch `codex/ticket-58-grid-trade-explorer`)

Status: **open on the feature branch; integration pending**. The newer
integration-base checklist added two paired-cycle presentation cases that still
need direct verification before this ticket can close.
The canonical Spot simulator now supports a declared base-asset fee on buys.
The gross fill retains its base quantity and native fee asset/amount; the legacy
FIFO ledger receives only net base holdings, pays gross quote notional, and
values the fee in quote at the fill price for summary metrics. The authoritative
allocation projection posts the native base debit and sizes the paired rung
sell from acquired base holdings. Sells remain quote-fee denominated. A
third-asset fee has no funding or valuation contract and remains explicitly
unavailable; it is never presented as computed.

The typed Studio fee policy and V2 configuration editor can select this model.
The bound dataset provides base and quote asset identity to the execution
config, and new durable data selections retain the base asset for research
build provenance. Canonical engine evidence is checked one-to-one against the
allocation ledger before the selected-result section reports a computed BTC
fee. A real-backend Playwright run on 5,000 deterministic synthetic candles
inspected that BTC fee in the V2 UI. No production-market performance claim is
made; the full-history qualification is recorded in
`analysis-reports/ticket-58-full-history-performance.md`.

Verification: 62 focused Python tests passed (engine projection, engine,
ledger, Ticket 54 configuration, Ticket 58 evidence); Ruff and `git diff
--check` passed; V2 TypeScript typecheck and build passed; one real-backend
Playwright inspector workflow passed. Ticket 53 data-binding tests could not
run in this worktree because `.studio/production-archive` is uninitialized;
the first isolated failure was archive initialization before the changed code.
The historical complete baseline gate was not requested or run.

## Answer (integration-base acceptance review, 2026-12-03)

Status: **complete on the feature branch; ready for integration**. The
integration branch's newer checklist added two paired-cycle presentation
cases. A canonical partial-fill run now verifies that the exact engine fill
price, base quantity, and quote amount remain in the typed fill dimension
while paired-cycle accounting is explicitly unavailable with
`partial_grid_fills_are_not_supported`. A separate canonical run verifies a
computed empty cycle list. V2 shows a distinct computed zero count or the
backend's unavailable detail, and the partial fill remains selectable with
its actual fields and the unavailable paired result.

After merging integration history through Ticket 113 into this feature branch,
the focused engine/Ticket 112/Ticket 58 Python set passed 54 tests; the final
Ticket 58 module passed 20 tests. V2 explorer, Results, and client tests passed
52 cases; TypeScript typecheck and V2 build passed; real-backend Playwright
desktop and 390 px cases passed on the canonical 5,000-bar synthetic seed.
The legacy production archive remains absent, so archive-dependent Ticket 53
tests were not repeated. The complete baseline gate was not requested.

## Answer (integrated, 2026-12-03)

Ticket 58 is resolved and locally integrated into
`codex/regime-aware-research-studio-migration` at merge commit `13f859b`.
Ticket 60 is the next research-studio implementation ticket; Ticket 61 remains
blocked until Ticket 60 is resolved and integrated.

## Answer (2026-12-12 follow-up)

The test6 diagnostic replay recovered twelve planned prices and two fills
without changing the original artifact, equity or paired-cycle count. Commit
490fb82 fixes the missing bootstrap event, separates planned prices from
managed rungs, retains the failed transition reason and improves the explorer.
Focused Python checks passed 69 + 7 tests. The Results and explorer component
run passed 70 tests, and Playwright verified the isolated annual reproduction.
See [the report](../../../analysis-reports/test6-grid-review/README.md) for
the exact scope, measurements, screenshots, fee-link and parity limitations.
The original resolved status is unchanged.
