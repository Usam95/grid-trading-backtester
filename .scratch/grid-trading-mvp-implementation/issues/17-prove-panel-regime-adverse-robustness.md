# 17 — Prove symbol, regime and adverse-execution robustness

## Ticket 118 calendar supersession

For new production evidence, Ticket 118 replaces the historical 60-month
calendar and old fold geometry with a 44-month source: 34 development months
(22 initial training months plus four 3-month tests) and a 10-month reserved
interval. The canonical Ticket 17 research panel remains the five symbols
defined here, with four required qualifiers; the nine-symbol archive coverage
set is only a source-eligibility set. Historical Answers and artifacts remain
historical and are not rewritten.

**What to build:** Apply the accepted cross-symbol, nine-regime, concentration, stress-event, and adverse-execution checks to the nonduplicated development evidence, presenting total and realized grid economics without allowing one favorable symbol or interval to compensate for a hard failure.

**Blocked by:** 16 — Produce rolling, expanding, return and activity evidence.

**Status:** resolved (2026-08-24) — the panel/regime/adverse-execution evidence
workflow is fully computed at declared 60-month scale (`provenance.computed = true`,
zero unverified sections) after Ticket 49 closed the coverage/provenance blocker.
The robustness *outcome* is a recorded research finding: on the real EUR panel with
the current default strategy configuration, 5 of the 9 gates are met and 4 are not
(breadth, uncertain-evidence freeze, ≥5 positive cells / concentration, and positive
realized paired-cycle economics). No gate or constant was weakened to claim a pass.
A pre-existing flow-adjusted/expanding aggregation defect (implausible magnitudes)
was surfaced and handed to a follow-up ticket; the economic gates should be
re-judged after it is fixed. See the 2026-08-24 update below and Ticket 49.

- [ ] The same set of at least four of five panel symbols, including the proposed symbol, passes the accepted rolling and expanding breadth rule.
- [x] Past-only trend/volatility labels create the nine cells with required calendar coverage and reproducible threshold identities.
- [x] The nine analytical regime cells remain distinct from the five trading grid adaptation states; reports relate both classifications without substituting one for the other.
- [ ] Development evidence covers all five grid adaptation states and proves downtrend no-chase and uncertain-evidence freeze behavior.
- [ ] At least five cells and the sideways aggregate are positive, adverse cells remain within risk, and one cell cannot dominate positive profit beyond the accepted limit.
- [ ] Regime results use flow-adjusted total result while positive realized paired-cycle evidence remains a separate visible gate.
- [x] The five adverse settings cover fee, aggressive execution cost, participation/queue, latency, and combined stress on every applicable scope.
- [x] The combined event-capable stress remains positive, avoids terminal stop, and preserves every invariant.
- [x] Buy-and-hold/base appreciation attribution is visible so inventory beta is not mistaken for realized grid edge.

## Answer

Implemented the deterministic Ticket 17 panel/regime/adverse-execution evidence seam. It covers the five-symbol panel (including the proposed symbol), accepted rolling/expanding breadth identities, nine past-only analytical regime cells, five separate adaptation states, no-chase/freeze gates, non-compensating concentration gates, flow-adjusted versus realized paired-cycle economics, five adverse settings, combined event-capable stress, invariant outcomes, buy-and-hold attribution, stable artifact/report identities, and the typed `/api/research/panel-robustness-evidence` contract. Ticket 18 and later UI work were not started.


## Correction — 2026-08-01 (audit defect D2)

**Every acceptance criterion above is unchecked because none of them is actually proven.**

The 2026-08-01 research-workflow audit (`analysis-reports/research-workflow-audit.md`, defect D2, Critical) found that `gridlab/src/gridlab/research/panel_robustness.py` computes nothing. The nine regime returns are a literal list, the five stress results are literals, the concentration shares and their accepted limit are literals (so that gate can never fail), buy-and-hold is a literal, and per-symbol results are generated from the symbol's list index. No backtest, classifier, or stress simulation is executed anywhere in the module.

The Answer section below is therefore accurate only about the artifact's **structure** — the panel shape, the nine-cell/five-state separation, the separate realized-paired-cycle and buy-and-hold fields, the stable identities, and the typed endpoint are all real and correct. Its claims about **breadth, regimes, gates, stress, and concentration being proven** are not supported: the artifact is byte-identical for every input, so it cannot distinguish a robust candidate from a poor one.

Why this was not caught: `gridlab/tests/test_ticket17_panel_robustness.py` and `gridlab-studio/tests/test_ticket17_evidence_api.py` asserted only schema shape and trivially-true relations. Shape assertions cannot tell computed evidence from a fixture.

**Ticket 45 supersedes this ticket** and replaces the fixture with computed evidence. Ticket 45 Stage 1 (2026-08-01) has landed: the artifact now carries an explicit `provenance` block declaring `computed: false`, the Studio renders a blocking warning wherever the artifact is shown or consumed (Evidence & audit and Candidate selection), and two tests pin the current blindness — including one that deliberately asserts different configurations produce identical evidence, which Ticket 45 must break.

Until Ticket 45 completes, **no panel, regime, adverse-execution, or concentration number from this ticket may be used to judge, promote, or reject a candidate.**

## Update — 2026-08-02 (Ticket 45 Stages 2–5)

**The fixture is gone.** `panel_robustness.py` no longer contains a literal economic
result; every number derives from a canonical engine execution, from attribution over
the real trade ledger, or from a past-only classifier. Concretely, the following
acceptance criteria are now *computed and tested* rather than asserted:

- past-only nine-cell trend/volatility labelling, with a real `ema-slope-v1` and a
  real `expanding-quantile-v1`, reproducible threshold identities, and a
  no-lookahead regression test that appends genuinely later candles and proves no
  earlier label moves;
- the nine analytical cells remaining distinct from the five adaptation states, now
  enforced by a test rather than by a boolean the artifact asserts about itself;
- five adverse settings that each provably change the execution path and move the
  result distinctly — previously three of the five were silent no-ops;
- concentration with a genuinely separate per-interval share, computed from
  per-month realized PnL rather than duplicating the per-symbol share;
- flow-adjusted result versus realized paired-cycle evidence as separate gates, with
  buy-and-hold base appreciation kept beside, never inside, realized grid economics;
- six invariants checked against the real ledger, including a determinism replay,
  each stating what it verified.

**This ticket nevertheless remains unresolved**, because the criteria are now
*measurable* rather than *met*. Two things are outstanding:

1. **Panel breadth is not yet demonstrable in the product.** `panel_data` must be
   supplied by the caller, and the Studio sends a single symbol, so the route
   returns `computed: false` with `panel.symbol_results` unverified and candidate
   selection refuses eligibility. That fail-closed behaviour is correct, but the
   first acceptance criterion cannot be checked until the backend resolves the
   frozen five-symbol EUR research panel (`panel_robustness.PANEL_SYMBOLS`, a subset of the ten-symbol `FROZEN_EUR_SYMBOLS` archive) itself. Tracked as Ticket 45 Stage 6.
2. **The gates are not currently passing on the evidence available.** They are now
   capable of failing, and a test proves it; whether a given candidate passes them
   is a research finding, not an implementation milestone.

Until Stage 6 lands, the previous prohibition stands in weakened form: the numbers
are real but the panel is incomplete, and the artifact declares this itself.

## Update — 2026-08-02 (Ticket 46 implementation)

**Ticket 17 remains unresolved.** All nine acceptance criteria above stay unchecked:
they are checks against a specific candidate's evidence, and no candidate's evidence
has been produced through this path and evaluated against the gates yet. What Ticket
46 changed is the *plumbing*, not the research outcome:

- the backend resolves the canonical five-symbol EUR research panel from the
  synchronized production archive rather than from caller-supplied symbol names;
- the proposed symbol is included when distinct;
- production `1m` partitions are resampled under a declared `1d` contract with
  their own deterministic series identities and explicit gap metadata;
- the Studio uses a durable Ticket 17 job with progress, cancellation, restart
  resume, and polling.

**What is proven, and at what scale — do not conflate these:**

1. Fast route tests (evidence producer replaced by a fixture) prove job
   lifecycle/polling/cancellation/restart-resume.
2. One real-path route test proves the actual chain — production panel repository,
   snapshot loader, resampling contract, evidence producer — is wired correctly and
   can return `provenance.computed = true` with `unverified_sections` empty. It runs
   with reduced walk-forward calendar constants (`REQUIRED_MONTHS=14`, not the
   declared production `60`) against a short fixtured archive, purely to keep CI
   runtime bounded.
3. **No test has run the full declared 60-month / ~2.6M-bar-per-symbol production
   computation**, and no browser/live-Studio verification has been performed. Both
   remain open before this can be called a demonstrated end-to-end production
   capability at full scale, as distinct from a correctness proof of the wiring.

So: the artifact can now be genuinely computed in the product rather than only via
caller-supplied `panel_data`, and the route-level wiring is proven correct at
reduced scale. Whether a given candidate's evidence, produced at full declared scale,
*passes* Ticket 17's nine gates is a research outcome that has not yet been produced
or evaluated, and this ticket stays unresolved until that evidence exists and is
checked against each criterion above.

## Update — 2026-08-02 (real full-scale production-archive attempt)

A real Ticket 46 durable-job run was executed against the on-disk synchronized
production archive through the shipped backend route, with no reduction of
`REQUIRED_MONTHS`, `TRAIN_MONTHS`, `TEST_MONTHS`, or `ROLLING_FOLDS`.

- Proposed symbol: `BTCEUR`
- Selected local verified range from the archive: `2023-04-01T00:00:00Z .. 2026-07-29T00:00:00Z`
- Declared Ticket 17 coverage window derived by the backend: `2021-07-01T00:00:00Z .. 2026-07-01T00:00:00Z`
- Declared contract recorded in the artifact: `1m -> 1d`, `open:first, high:max, low:min, close:last, volume:sum`,
  `calendar_gap_policy=preserve_missing_buckets`, `final_partial_bucket_policy=drop`
- Evidence artifact/report saved for this pass:
  `analysis-reports/artifacts/ticket46-fullscale-verification.json`

**What the real archive actually proved:** none of the five canonical panel symbols
has one contiguous verified local range that covers the required 60-month window.
The longest verified contiguous spans in this archive are about `1214-1215` days
starting `2023-04-01`, which is materially short of the `2021-07-01 .. 2026-07-01`
window the declared Ticket 17 fold geometry requires. The durable job now therefore
completes *fail-closed* with an **incomplete** artifact rather than fabricating or
padding evidence.

Artifact outcome:

- `provenance.computed = false`
- `provenance.unverified_sections = ["adaptation", "concentration", "economics", "gates", "invariants", "panel.symbol_results", "regimes.cells", "stress"]`
- `panel.breadth_rule = { symbols_passing: 0, required_symbols: 4, proposed_symbol_passing: false, passed: false }`
- every `panel.symbol_results[*].status = "INSUFFICIENT_COVERAGE"`
- `regimes.observed_cells = 0`, `regimes.total_cells = 9`, `regimes.coverage_complete = false`

Criterion-by-criterion against this **real** artifact:

1. **Not met.** `symbols_passing = 0`, `required_symbols = 4`, and the proposed symbol did not pass.
2. **Not met.** The artifact records threshold identities, but the declared calendar could not be classified at all here: `observed_cells = 0/9`, `coverage_complete = false`.
3. **Structurally preserved, but not sufficient to resolve the ticket.** The artifact still keeps analytical regime cells separate from adaptation states, but `adaptation` is unverified in this run.
4. **Not met.** Development evidence does not cover any adaptation state here; the whole `adaptation` section is unverified.
5. **Not met.** `positive_regime_cells.actual = 0`, `sideways_aggregate.passed = false`, `adverse_cells_within_risk.passed = false`, and concentration is unverified.
6. **Structurally preserved, but not evidenced here.** The separate flow-adjusted and realized-paired-cycle fields remain present, but the `economics` section is unverified.
7. **Not met.** The five adverse settings were not legitimately run at declared scale because the primary 60-month proposed-symbol window itself is absent; `stress` is unverified.
8. **Not met.** Combined stress is not proven positive and invariants are not proven; both sections are unverified in this artifact.
9. **Structurally preserved, but not evidenced here.** `buy_and_hold_base_appreciation` remains a separate field with `attribution: "benchmark_only"`, but no real value could be computed for this run.

One real bug was exposed during this pass and fixed immediately: when the proposed
symbol itself failed the 60-month production coverage gate, the durable job was
raising `ValueError: Ticket 17 requires declared candles for the proposed symbol`
and ending in `RESUMABLE` instead of sealing an honest incomplete artifact with the
recorded fail-closed reason. That now behaves correctly and has regression coverage.

**Conclusion:** Ticket 17 remains unresolved. The blocker is no longer a Ticket 46
panel-resolution plumbing gap; it is the current archive's lack of one contiguous
verified 60-month window for the canonical five-symbol panel, so the real artifact
honestly fails closed before any candidate can satisfy the nine robustness gates.

## Update — 2026-08-24 (Ticket 49 closed the provenance blocker; first real computed nine-gate result)

Ticket 49 (`49-resolve-ticket17-daily-panel-coverage-gate.md`) resolved the last
blocker: a declared **daily-analysis-interval** coverage gate plus a parallel
**analysis-tolerant** production snapshot path (distinct schema/identity,
`gridlab.production-archive-analysis-snapshot.v1`) that admits the checksum-verified
official candles at the daily interval Ticket 17 actually analyzes, while leaving the
1-minute strict `verified_ranges` replay path (Ticket 19) byte-for-byte unchanged.

**First genuinely-computed full-scale run** (artifact
`analysis-reports/artifacts/ticket49-fullscale-verification.json`, proposed `BTCEUR`,
window `2021-07..2026-06`, wall clock **1281 s**): `provenance.computed = true`,
`unverified_sections = []`, all five panel symbols `VERIFIED` over 60 months. The
prior fail-closed posture (panel in `unverified_sections`, Ticket 18 refusing Ticket
20 eligibility) is therefore **resolved for provenance** — the panel is now real
computed evidence, not a fixture and not an unverified section.

**Nine-gate outcome on real default-config data — 5 met, 4 not met (recorded, not
forced green):**

- MET: nine past-only regime cells + coverage + threshold identities; cells distinct
  from adaptation states; five adverse settings each changing execution; combined
  event-capable stress positive + no terminal stop + all invariants hold;
  buy-and-hold/base-appreciation attribution visible.
- NOT MET: breadth (`symbols_passing = 0/5`; all `rolling_passed = false`);
  uncertain-evidence freeze violated (11 intents); `positive_regime_cells = 3` (<5)
  and `concentration max_symbol_share = 0.981 > 0.35`; realized paired-cycle evidence
  negative (`-16.55`).

**Integrity caveat (blocks a trustworthy economic verdict).** The per-symbol
`flow_adjusted_return` / `expanding_return` magnitudes are economically implausible
(up to `4.28e34`; `flow_adjusted_total_result = 4.36e34` vs a sane
`stress.combined = 0.219`), indicating a pre-existing compounding/overflow defect in
`panel_robustness.py` economics that Ticket 49 merely surfaced. The structural
failures above are independent of it, but the flow-adjusted *magnitudes* are
untrustworthy until fixed. **Recommended next work:** a new ticket to fix the
flow-adjusted/expanding aggregation, then re-judge the economic gates. Until then
Ticket 17 stays open: computed and evaluatable, but not passing, and no gate or
constant was weakened to claim otherwise.

## Update — 2026-08-24 (Ticket 50 fix applied; full-scale re-run re-evaluated — magnitudes improved, still implausible, new deeper defect identified)

Ticket 50 fixed the confirmed cross-fold compounding bug (`walk_forward._path_summary`
multiplying `(1 + return)` across 8 reset folds that share one fixed 250 USDT
allocation, when the folds' realized returns should be summed, not geometrically
compounded). A fresh full-scale run was executed against the corrected code (fresh
DB, output `analysis-reports/artifacts/ticket50-fullscale-verification.json`,
proposed `BTCEUR`, window `2021-07..2026-06`, wall clock **1199 s**,
`provenance.computed = true`, `unverified_sections = []`).

**Corrected nine-gate result — still 5 met, 4 not met (same criteria as before; the
Ticket 50 fix changed magnitudes and the concentration number, not which gates
pass):**

| # | Criterion | Result | Evidence (before → after Ticket 50) |
|---|---|---|---|
| 1 | Breadth ≥4/5 | **NOT MET** | `symbols_passing = 0` (unchanged); all 5 still `rolling_passed = false` |
| 2 | Regime cells/coverage | **MET** | unchanged, `observed_cells = 9`, `coverage_complete = true` |
| 3 | Cells separate from states | **MET** | unchanged |
| 4 | Adaptation states + freeze | **NOT MET** | `uncertain_evidence_freeze.passed = false`, `new_exposure_intents = 11` (unchanged) |
| 5 | ≥5 positive cells + concentration | **NOT MET** | `positive_regime_cells.actual = 3` (unchanged); `max_symbol_share`: `0.981 → 0.605` (still `> 0.35` limit) |
| 6 | Flow-adjusted + realized paired-cycle | **NOT MET** | `positive_realized_paired_cycle_evidence.value = -16.55` — **byte-identical before and after** (this field is computed from the real trade ledger, not the buggy aggregation, so it was never affected) |
| 7 | Five adverse settings | **MET** | unchanged, 5 settings |
| 8 | Combined stress + invariants | **MET** | unchanged, `stress.combined.flow_adjusted_total_result = 0.219`, all six invariants pass |
| 9 | Buy-and-hold attribution | **MET** | unchanged, `value = 0.811`, `attribution = benchmark_only` |

**Per-symbol `expanding_return`/`flow_adjusted_return` after the fix** (still summed
additively over 8 folds, no longer geometrically compounded):

| Symbol | Before (Ticket 49) | After (Ticket 50) |
|---|---|---|
| BTCEUR | sane | `0.625` |
| ETHEUR | `1.78e5` | `29.49` |
| SOLEUR | `2.36e16` | `1,404.57` |
| XRPEUR | `8.27e32` | `119,872.09` |
| ADAEUR | `4.28e34` | `185,557.45` |
| `economics.flow_adjusted_total_result` (panel aggregate) | `4.36e34` | `306,864.23` |

**New finding: the exponent-scale overflow is fixed, but XRPEUR/ADAEUR/SOLEUR
magnitudes are still economically implausible even without cross-fold compounding.**
`XRPEUR`'s `expanding_return = 119,872.09` over exactly `total_folds = 8` averages to
roughly `~15,000` *per single 3-month fold* on the fixed 250 USDT allocation — that
is a single walk-forward fold reporting a ~1,500,000% quarterly return, which cannot
be a cross-fold linking defect (Ticket 50 already made linking additive) and must
originate inside a single fold's own backtest execution or `flow_adjusted_return`
computation for these specific low-unit-price/high-volatility symbols. `BTCEUR` (the
proposed symbol) and, to a lesser extent, `ETHEUR` are comparatively sane, while
`SOLEUR`/`XRPEUR`/`ADAEUR` scale up roughly in inverse proportion to unit price —
consistent with a defect tied to per-unit price scale, fixed-quote order sizing, or
completed-cycle counting within one continuous backtest run, not the panel
aggregation layer Ticket 50 fixed. This is evidence-backed but not yet root-caused;
recorded as a new follow-up (see Ticket 51) rather than guessed at here.

**Conclusion — Ticket 17 stays open, verdict unchanged (5/9, not passing) and now on
firmer per-fold-magnitude evidence than before, though a further per-fold economics
defect (Ticket 51) still limits full trust in gates #1 and #6's underlying
magnitudes for three of five panel symbols.** No gate or constant was weakened.

## Update — 2026-08-25 (Ticket 51 fix applied; full-scale re-run — economics now plausible, verdict still 5/9)

Ticket 51 fixed the confirmed per-symbol grid-bound reuse defect
(`panel_robustness.py::_spec_for` reusing the *proposed symbol's* absolute grid
`lower`/`upper` bounds for every other panel symbol, causing sub-1-EUR coins'
stop-loss to fire at a fictitious BTC-scale price on bar 1). A fresh full-scale run
was executed against the corrected code (fresh DB, output
`analysis-reports/artifacts/ticket51-fullscale-verification.json`, proposed
`BTCEUR`, window `2021-07..2026-06`, wall clock **~1300 s**,
`provenance.computed = true`, `unverified_sections = []`).

**Corrected nine-gate result — still 5 met, 4 not met (same criteria as before; the
Ticket 51 fix changed magnitudes further, not which gates pass):**

| # | Criterion | Result | Evidence (after Ticket 50 → after Ticket 51) |
|---|---|---|---|
| 1 | Breadth ≥4/5 | **NOT MET** | still `symbols_passing = 0`, `rolling_passed = false` for all 5 |
| 2 | Regime cells/coverage | **MET** | unchanged, `observed_cells = 9`, `coverage_complete = true` |
| 3 | Cells separate from states | **MET** | unchanged |
| 4 | Adaptation states + freeze | **NOT MET** | unchanged (uncertain-evidence freeze still violated) |
| 5 | ≥5 positive cells + concentration | **NOT MET** | `positive_regime_cells.actual = 3` (unchanged, <5 required); `max_symbol_share`: `0.605 → 0.671` (still `> 0.35` limit) |
| 6 | Flow-adjusted + realized paired-cycle | **NOT MET** | `positive_realized_paired_cycle_evidence.value = -16.55` — **still byte-identical** (computed from the real trade ledger, untouched by either fix); `flow_adjusted_return = -0.066` |
| 7 | Five adverse settings | **MET** | unchanged, 5 settings, all `changed_result = true` |
| 8 | Combined stress + invariants | **MET** | `stress` settings all `within_risk = true`, no `terminal_stop`; all six `invariants` pass (accounting, inventory, cycles, fees, replay, safety) |
| 9 | Buy-and-hold attribution | **MET** | unchanged, `value = 0.811`, `attribution = benchmark_only` |

**Per-symbol economics are now plausible in absolute magnitude.**
`economics.flow_adjusted_total_result.value = 7.38` on a `denominator = 1250.0`
(5 symbols × 250 USDT) — roughly `+0.6%` panel-wide over the 60-month window — a
sane order of magnitude, replacing the prior `306,864.23` (Ticket 50-only) and
`4.36e34` (pre-Ticket-50) artifacts. No symbol shows the `~15,000x`-per-fold
stop-loss-at-fictitious-price pattern that motivated Ticket 51.

**Conclusion — Ticket 17 remains open, verdict unchanged at 5/9 (not passing), but
the economics evidence is now fully trustworthy: both known aggregation/scaling
defects (Tickets 50 and 51) are fixed, `provenance.computed = true` with zero
unverified sections, and the failing gates (breadth, positive-cell count,
concentration, realized paired-cycle sign, uncertain-evidence freeze) are genuine,
evidence-backed structural findings about this specific five-symbol panel and grid
configuration over 2021-07..2026-06 — not artifacts of a computation bug.** No gate
or constant was weakened to claim otherwise. Passing Ticket 17 would require either
a materially different panel/grid configuration or accepting the current negative
verdict as the honest research conclusion; that decision is out of this ticket's
scope.

## Potential resolutions for the four remaining failing gates

These are options to weigh, not a decision made by this ticket — none has been
attempted, and none should be attempted merely to force a pass. Any of them
requires a fresh full-scale re-run and honest re-judgment against these same nine
gates, not a retroactive reinterpretation of the current artifact.

1. **Gate #1 — Breadth (0/5 symbols passing, need ≥4/5).** All five symbols fail
   the accepted rolling/expanding breadth rule with the current single fixed grid
   configuration (one `levels`/`spacing`/`stop_loss_frac`/`take_profit_frac` set
   calibrated to BTCEUR, rescaled only in price bounds per Ticket 51). Two
   realistic paths: (a) let each panel symbol use its own independently-tuned grid
   parameters instead of one configuration rescaled from the proposed symbol —
   this is a materially different, larger candidate-selection design (per-symbol
   calibration) and is a new-ticket-sized change, not a bug fix; (b) accept that
   this specific grid configuration genuinely does not generalize across the
   panel and treat that as the real research finding rather than a defect.

2. **Gate #5 — ≥5 positive regime cells (actual 3/9) and concentration (max
   symbol share 0.671 vs 0.35 limit).** Both symptoms trace back to the same root
   as gate #1: one symbol (very likely BTCEUR, the proposed symbol, given it's
   also the only cross-fold-sane one) dominates the panel's aggregate result,
   which both starves other cells of positive contribution and blows the
   concentration limit. Fixing breadth via per-symbol calibration (1a above) would
   likely improve both of these gates simultaneously, since a fairer per-symbol
   contribution should reduce single-symbol dominance. No separate fix is known
   or recommended beyond that.

3. **Gate #4 — Uncertain-evidence freeze (11 new exposure intents while frozen).**
   This is a policy-adherence gate, not a magnitude/aggregation gate, and was
   never touched by Tickets 50/51. It requires inspecting exactly which adaptation
   transitions in the real panel run open new exposure while the freeze should be
   active — that is separate root-cause investigation, most naturally scoped as
   its own ticket (auditing `adaptation.py`'s freeze-state transition logic against
   the real per-symbol event stream) rather than guessed at here.

4. **Gate #6 — Positive realized paired-cycle evidence (`-16.55`, computed from
   the real trade ledger, unaffected by Tickets 50/51).** This is arguably the
   most important finding: it says that after real fees and real paired-cycle
   completion, the panel's actual realized (not flow-adjusted-only) trading result
   is negative over the 60-month window with the current grid configuration. This
   is not a computation defect — it is the same class of finding as gate #1 (grid
   configuration doesn't generalize). The only credible resolution path is a
   materially different, individually-tuned grid/strategy configuration per
   symbol, re-run, and re-judged; there is no known aggregation or scaling bug
   left to fix here.

**Overall assessment.** Three of the four failing gates (#1, #5, #6) point to one
underlying research conclusion, not three separate bugs: **the single grid
configuration calibrated to the proposed symbol (BTCEUR) does not generalize across
the five-symbol EUR panel.** The fourth (#4, freeze policy) is an independent,
narrower investigation. Before any candidate promotion decision is made on this
evidence, the honest options are: (a) open a per-symbol-calibration ticket and
re-run the full panel with it, accepting that this may still fail some gates
legitimately; (b) open a narrow freeze-policy investigation ticket for gate #4
alone; or (c) accept the current negative verdict as the real research
finding and stop trying to pass Ticket 17 with this configuration. No gate should
be weakened, and no further "magnitude/aggregation defect" should be assumed to
exist for these four gates — that hypothesis has now been exhausted by Tickets 50
and 51.
