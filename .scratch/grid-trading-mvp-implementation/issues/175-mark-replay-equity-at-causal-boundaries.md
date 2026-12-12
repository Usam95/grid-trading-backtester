# 175 — Mark replay equity at causal execution boundaries

Type: correctness / historical risk evidence
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Make single-symbol Spot replay drawdown and exposure describe when the grid allocation actually held inventory. Carry the corrected, versioned metrics from the engine through stored evidence, Research Results and the Search drawdown tie-break.

The audit reproduced both directions on a 100/120/80/100 bar. A close BUY created a reported drawdown from earlier prices while the allocation still held only quote asset. A close SELL erased the earlier exposure of 1 ETH. The audit also found a flat-run exposure count equal to its sample count and nonfinite annualized metrics on a short run.

## Acceptance criteria

- [ ] Include starting grid allocation equity in the high-water mark. Mark known price observations using the allocation state effective at that observation, including fees, bootstrap acquisition and terminal disposal. Preserve end-of-run marked value and keep the independent conservative liquidation-equity risk calculation distinct.
- [ ] Document and version how historical risk handles unknown high/low chronology. Report a declared bound or explicit ambiguity when sequence matters, and expose the definition in the evidence and Results. Preserve any legacy close-only or intrabar metric under its original semantics.
- [ ] Distinguish total observations from observations with grid inventory. Undefined or nonfinite annualized results serialize as explicitly unavailable in strict JSON.
- [ ] New Search or candidate comparisons use compatible metric identities. Preserve older artifacts, prevent silent cache reuse across changed semantics, and record which historical rankings or gates may need recomputation. Preserve the declared median-quarterly-return primary metric and existing thresholds.

## Focused regression tests

- [ ] Reference replay, two hand-calculated close BUY/SELL traces and a first-bar fee or loss. Assert no pre-acquisition exposure, no erased pre-sale exposure and no omitted opening peak.
- [ ] Reference replay, one gap and one ambiguous high/low case. Assert the documented bound or ambiguity and verify terminal disposal updates the final mark once.
- [ ] Metrics and serialization, a 510-bar flat series and a profitable four-minute series. Assert zero exposed observations, the full sample denominator and finite or explicitly unavailable CAGR and Calmar in strict JSON.
- [ ] Search and Results, two otherwise tied trial artifacts with materially different causal drawdowns, plus a legacy metric artifact. Verify the corrected order, identity handling and backend-supplied values in Results.

## Reuse and boundaries

Reuse Ticket 126's close-time fill contract, Ticket 143's Search ranking contract and Ticket 151's evidence display conventions. The existing tickets retain their recorded scope. Use deterministic synthetic inputs for this ticket. Portfolio replay, tuning economic thresholds and recalculating historical campaigns are separate work.

## Answer

The reference accounting loop now computes risk over ordered allocation equity. It starts at the opening allocation, records causal open/fill/close marks, orders the high before the low for stable inventory, and discloses where an intrabar fill prevents reliable assignment of extrema. Terminal disposal retains the execution mark, and the historical OHLC measure remains separately named. Exposure samples and strict JSON annualization are covered by replay and metric regressions.

Studio persists the metric policy and ambiguity with the artifact and describes them in Results. Search refuses mixed policies, and candidate admission requires matching Search and independently derived rolling-fold policies. Run-evidence and development-execution identities changed. Past artifact values stay historical. Drawdown tie-breaks, Calmar and exposure interpretations may need recomputation under these semantics.

Focused checks passed for the causal replay, metrics, Search and candidate-ranking projection, Results overview and execution identity, including opening gap, close BUY and close SELL, terminal disposal and incompatible legacy/current ranking. Static review found and addressed a missing-identity path for current evidence. No historical campaign was rerun.
