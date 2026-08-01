# 42 — Fix Experiments symbol synchronization and stale Decision Insight

**What to build:** Eliminate the silent symbol-desynchronization defects on the Research → Experiments page (`gridlab-studio/frontend-typed/src/App.tsx`) so that exactly one authoritative selected symbol drives every section of the Experiments setup flow, and the "Why this starting grid was suggested" (Decision Insight / canonical-adaptive) card reflects the operator's actual selected symbol, range, and configured grid instead of a hard-coded BTCEUR/100 example.

**Blocked by:** none.

**Status:** resolved

## Background

A UX audit of the Experiments screen (`analysis/ui/experiments-workflow-analysis.html`) traced a reported bug — "when I choose XRP above, the sections below still show BTC" — to three independent, code-confirmed defects in `ResearchWorkspace`/`StrategyFields`/`ProductionSetupGuidance` in `App.tsx`:

1. **Silent symbol fallback.** The "EUR production symbol" dropdown lists catalog-only symbols that have no local dataset yet (suffixed `"· local archive pending"`). Selecting one calls `selectProductionSymbol` → `syncSelectedDataset`, whose `ordered.find(dataset => dataset.symbol === requestedSymbol) ?? ordered[0]` silently substitutes the first locally-available symbol (BTCEUR, by `display_order`) with **no toast, inline error, or visual indication** that the requested symbol was rejected. The dropdown value and every downstream widget (verified range list, replay-start price, grid center, ladder preview, run summary, run request payload) snap back to BTCEUR.
2. **Duplicate, non-authoritative Symbol control.** "Strategy Settings → 01 Market & data" renders a second, fully-editable `Symbol` text input bound to `draft.symbol`, which is not disabled in production mode. The production run request always uses `selectedDataset.symbol` (derived from `selectedSymbol`), never `draft.symbol`, so edits to this field are silently discarded. A `useEffect` only re-anchors `draft.symbol` back to `selected.symbol` when the verified-range identity changes, not on every render, so manual edits can persist out of sync indefinitely.
3. **Static Decision Insight card.** `characterizeCanonicalAdaptive` is called exactly once on mount with a hard-coded `{ symbol: "BTCEUR", reference_price: "100.00", activation_price: "100.00", ... }` payload (`useEffect` dependency array is `[research]` only), so the "Why this starting grid was suggested" card — rendered three times across the setup flow — never matches the operator's actually selected symbol/range/grid (e.g. real configured grid center 6244.33 EUR vs. the card's fixed "96–104 EUR around activation 100.00").

Full write-up, code line references, and reproduction steps: `analysis/ui/experiments-workflow-analysis.html` (findings F1, F2, F3).

## Acceptance criteria

- [x] Selecting a catalog symbol that has no local dataset never silently substitutes a different symbol. The UI either (a) keeps the operator's chosen symbol visibly selected and blocks/disables the rest of the setup flow with an explicit inline message plus a one-click action to synchronize that symbol, or (b) prevents the not-yet-synchronized symbol from being selectable at all (e.g. disabled `<option>`) — in either case `selectedSymbol` state must never diverge from what the UI displays without an explicit, visible reason shown to the operator.
- [x] The "EUR production symbol" dropdown visually groups or otherwise unambiguously distinguishes locally-ready symbols from archive-pending symbols before selection (e.g. `<optgroup>` "Ready locally" / "Needs synchronization"), not only via a text suffix inside the option label.
- [x] There is exactly one authoritative, editable representation of "which symbol is selected" in production mode. The redundant "01 Market & data" free-text Symbol input is either removed and replaced with a read-only display bound to `selected.symbol` (with a control that scrolls/focuses the authoritative dropdown), or made genuinely disabled/read-only in production mode — it must never accept an edit that has no effect and never diverge from `selected.symbol`.
- [x] In synthetic mode, the "01 Market & data" Symbol field continues to work as an ordinary editable input (no regression to the synthetic sandbox flow).
- [x] The Decision Insight ("Why this starting grid was suggested") card reflects the operator's actual current selection: it is recomputed (or clearly, honestly relabeled as illustrative/generic) whenever `selectedSymbol`, `selectedRange`, or the configured grid bounds change, using the real replay-start price and symbol rather than the fixed BTCEUR/100 payload. If backend/domain constraints make a fully reactive per-symbol characterization infeasible within this ticket, the card must at minimum stop presenting fixed demo values as if they explain "this replay" — copy must make the illustrative nature explicit.
- [x] A frontend/browser test reproduces the original bug scenario (select an archive-pending symbol via the "Find a symbol" filter + "EUR production symbol" dropdown) and asserts the fix: no silent revert, and a visible, correct explanation is shown instead.
- [x] A frontend test covers editing/inspecting the "01 Market & data" Symbol field in production mode and asserts it stays consistent with `selected.symbol` (or is disabled), with no discarded-edit divergence.
- [x] A frontend test asserts the Decision Insight card content changes (or is honestly labeled generic) when the selected symbol/range/grid changes, rather than remaining permanently pinned to the BTCEUR/100 payload.
- [x] No change to the Ticket 40 dataset/archive contract, Ticket 41 durable job execution model, grid adaptation semantics, candidate selection, promotion gates, or Paper/Testnet/live authority is introduced by this ticket.
- [x] Existing Experiments frontend/browser tests continue to pass; `frontend-typed` typecheck, unit tests, and build succeed.

## Definition of done

- [x] Manually selecting an archive-pending symbol on Experiments no longer silently reverts to BTCEUR; the operator sees an explicit, correct explanation and a clear path to synchronize the symbol.
- [x] Only one control governs the selected symbol in production mode; the previously-dead "01 Market & data" Symbol input can no longer diverge from the authoritative selection.
- [x] The Decision Insight card no longer misrepresents a fixed BTCEUR/100 example as if it reflects the operator's real, current configuration.
- [x] New/updated frontend unit and browser tests covering the three fixes pass; `frontend-typed` typecheck/tests/build pass; no regressions in existing Experiments coverage.
- [x] `analysis/ui/experiments-workflow-analysis.html` findings F1, F2, and F3 are resolved; the artifact may be updated with a short "Resolved in Ticket 42" note.

## Comments

Source analysis: `analysis/ui/experiments-workflow-analysis.html`, produced from a live-UI screenshot review plus a source read of `gridlab-studio/frontend-typed/src/App.tsx` (approx. lines 1839–2345 for state/selection wiring, 379–384 for the duplicate Symbol field, 1888–1918 for the hard-coded canonical-adaptive call).

## Answer

Fixed all three defects in `gridlab-studio/frontend-typed/src/App.tsx`:

1. **No more silent fallback.** `syncSelectedDataset` gained an `allowMissingSymbol` option used only by the interactive "EUR production symbol" dropdown handler (`selectProductionSymbol`); other callers (initial load, refresh, cross-page handoff) keep their existing default-choosing behavior. When the operator picks an archive-pending catalog symbol, `selectedSymbol` now keeps their exact choice — `selected` naturally resolves to `undefined`, which the existing "no verified local dataset" empty-state block already renders, now with symbol-specific copy ("`AVAXEUR` isn't downloaded locally yet…") and a `Synchronize AVAXEUR` button that targets that one symbol via `startArchiveSync(symbol)`. The dropdown itself now guarantees the selected (possibly pending) symbol always stays listed regardless of the current filter text, and groups options into `<optgroup>` "Ready locally" / "Needs synchronization" instead of a text suffix alone. The "Run production-history backtest" button was already correctly gated on `selectedRange`, so it stays disabled for a pending symbol with no code change needed there.
2. **One authoritative Symbol control.** The "01 Market & data" Symbol input is now `disabled`/`readOnly` in production mode (still bound to `draft.symbol`, which mirrors `selected.symbol`), so it can never accept a discarded edit or silently diverge; it remains a normal editable input in synthetic mode.
3. **Reactive, honest Decision Insight.** Extracted the seam request into `canonicalAdaptiveRequestFor(symbol, referencePrice)` and added a `useEffect` that recomputes it from the real selected production symbol and real replay-start price whenever `mode`/`selected.symbol`/`selectedRange.start_open_price` change — but only once a concrete production dataset is actually selected, to avoid sending an invalid request while the archive is still loading or a symbol is pending. Synthetic mode intentionally keeps the original fixed illustrative BTCEUR/100 example (making an arbitrary synthetic symbol reactive is out of scope and was found to be unsafe — see below). `CanonicalAdaptiveCard` now takes a `reflectsCurrentSelection` flag and words its explanation accordingly ("your currently selected {base}/{quote} symbol…" vs. "an illustrative {base}/{quote} example…").

A first implementation made the seam request reactive to `draft.symbol` in both modes, which regressed: on initial load `draft.symbol` can transiently hold a non-EUR synthetic default before the production archive resolves a real symbol, and the backend correctly rejected that as invalid (three `422` console errors caught by the Playwright root-page-load assertion in `migrated-backtest.spec.ts`). The fix was narrowed to only recompute in production mode once `selected.symbol` is a real, verified dataset symbol; synthetic mode keeps sending the original fixed, always-valid example.

Verification: `pnpm run typecheck`, `pnpm run test` (21/21, including 3 new regression tests for the three fixes), `pnpm run build`, and `pnpm run test:browser` (10/10 executed specs, 1 pre-existing skip) all pass using the vendored `.tools/node-v24.14.0-win-x64` + `.tools/pnpm-portable.cmd` toolchain. No backend, contract, or dataset-workspace changes were made.

`analysis/ui/experiments-workflow-analysis.html` has been updated with a "Resolved in Ticket 42" note against findings F1, F2, and F3.

