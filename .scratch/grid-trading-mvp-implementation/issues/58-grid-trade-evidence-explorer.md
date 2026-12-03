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

**Status:** ready-for-agent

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

- [ ] The explorer displays real result candles, grid plan epochs, and canonical
  fills and proves each marker resolves to exact backend evidence.
- [ ] Zoom, pan, presets, layer toggles, crosshair, table/chart selection, and
  evidence inspection work on desktop and narrow viewports.
- [ ] Partial fills, multiple fills in one candle, fees in non-quote assets,
  epoch changes, cancelled orders, terminal disposal, and safety events are
  represented without misleading reconstruction.
- [ ] Partial grid fills remain visible with their actual fill details when
  paired-cycle evidence reports partial_grid_fills_are_not_supported.
- [ ] A computed zero cycle count and unavailable paired-cycle evidence have
  distinct backend-derived presentation states; no cycle is inferred from trade
  markers or candle crossings.
- [ ] Market downsampling retains all material execution/event references and
  clearly reports source versus returned point counts.
- [ ] A missing evidence dimension is shown as unavailable, not synthesized.
- [ ] Navigating between two projects with repeated job/result identifiers cannot
  render a section cached for the other project, and an incomplete Results port
  is rejected before a detail request.
- [ ] Performance remains usable on a full-history result under a declared point
  and event budget.
- [ ] Backend contract/property tests, frontend interaction/accessibility tests,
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
