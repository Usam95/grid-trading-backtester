# 49 — Resolve Ticket 17 via a declared daily-analysis-interval panel coverage gate

**What to build:** Make the backend select the Ticket 17 panel evaluation window
from a declared **daily-analysis-interval** coverage/continuity gate that matches
the interval Ticket 17 actually analyzes, instead of from the **1-minute strict
replay** `verified_ranges`. Genuine, sparse, official sub-daily gaps must be
tolerated (below a declared threshold) yet recorded and carried into gap metadata
and `regimes.coverage_complete`; genuine daily-level discontinuity must still fail
closed. Then run the now-computable full-scale panel artifact once, evaluate
Ticket 17's nine acceptance gates against it, and record the findings so Ticket 17
can be resolved or its real research outcome recorded.

**Blocked by:** none (Ticket 45 and Ticket 46 plumbing are merged/complete).

**Blocks / enables:** 17 (this is the last known blocker for Ticket 17 being
*evaluatable* at declared 60-month scale).

**Status:** resolved (coverage-gate scope complete; the panel is now fully
computed. Ticket 17's own economic verdict is a recorded research finding —
see the final update.)

## Root cause (evidence-backed, 2026-08-24)

The prior Ticket 17 / Ticket 46 conclusion — "the archive lacks one contiguous
verified 60-month window" — is correct at 1-minute strict granularity but its
**cause was not a missing download**. I dumped `verified_ranges` vs
`analysis_ranges` for all ten archived symbols and inspected the partition
manifests directly:

- Every panel symbol's `analysis_ranges` is (essentially) one continuous span
  (e.g. `BTCEUR` analysis `2020-01-03 .. 2026-07-29`). The partitions **are**
  downloaded and `verification_status = "verified"` (checksum-valid, admitted from
  the official source).
- The `verified_ranges` are fragmented at **identical month boundaries across
  every symbol** (`2021-08→10`, `2021-12→2022-01`, `2023-03→04`, etc.). These are
  not per-market listing gaps; they are simultaneous official-source sparse gaps
  affecting all EUR pairs.
- The excluded months carry small `quality.gaps` findings — real minutes with no
  admitted official candle — so `_verified_ranges` (strict, `include_quality_findings=False`)
  drops them while `_analysis_ranges` (`include_quality_findings=True`) keeps them.

Measured sizes of the in-window (`2021-07 .. 2026-07`) gap months for BTCEUR:

| Month   | rows / 44640 | missing minutes | ≈ missing full days |
| ------- | ------------ | --------------- | ------------------- |
| 2021-08 | 44369        | 271             | 0.19                |
| 2021-09 | 43080*       | 120             | 0.08                |
| 2021-12 | 44639        | 1               | 0.00                |
| 2023-03 | 44559        | 81              | 0.06                |

(*Sept has 43200 minutes.) Every in-window gap month is **sub-daily sparse**
(≤ ~0.2 of a single day, spread out). At the **daily** interval Ticket 17 actually
analyzes, each such month is effectively complete: a day missing a few of its 1440
minutes still yields a valid daily OHLCV bar (`open=first, high=max, low=min,
close=last, volume=sum`).

**Therefore the blocker is a gate mismatch, not absent data.** Panel window
selection in `gridlab-studio/backend/panel_robustness_jobs.py` requires a single
1-minute `verified_ranges` item to cover the 60-month window
(`_range_covers(item, window_start, window_end)` over `dataset["verified_ranges"]`).
No symbol satisfies that because of genuine sparse sub-minute-level absence — a
granularity Ticket 17 never uses. Re-downloading cannot fix it: the official
source does not contain those minutes.

## Why this is not a weakening of the fail-closed posture

Per the project contract (`AGENTS.md`, "Data and Experiments"):

> Descriptive Data analysis may use checksum-valid official candles and report
> gaps or excluded malformed rows explicitly. **Strict replay** requires a
> continuous backend-owned verified range with no disqualifying findings.

Ticket 17 is **daily research evidence**, not 1s/trade strict replay (that is
Ticket 19). Selecting its window with a declared daily-interval coverage gate that
reports sub-daily gaps explicitly is the *descriptive-analysis* rule applied at the
correct interval. The 1-minute strict `verified_ranges` used by Ticket 19 strict
replay is **left untouched**. This ticket changes which gate Ticket 17 uses, not
how honest the gate is: genuine daily discontinuity must still fail closed, and all
tolerated sub-daily gaps must remain visible in the artifact.

## Central design decision (owned here, recorded for the record)

**Decision:** Panel window eligibility for Ticket 17 is measured at the panel's
**declared analysis interval (`1d`)**, using a new backend-owned daily-coverage
gate, not at 1-minute strict `verified_ranges`.

Rationale: the analysis interval is daily; the resampling contract already declared
in Ticket 46 (`1m -> 1d`, `preserve_missing_buckets`, drop final partial bucket)
already produces the daily bars and their gap metadata. Requiring 1-minute
perfection over 60 months when the official source has sparse gaps is the wrong
gate and permanently, incorrectly, fails a clean daily calendar closed.

**Tolerance policy (declared, must be tested):**

- A daily bucket is *admissible* if it has at least one admitted official 1-minute
  candle in the day (so its OHLCV is well-defined). A daily bucket with **zero**
  admitted minutes is a genuine daily-level gap.
- A symbol passes coverage for the window iff the window is **daily-contiguous**:
  no genuine daily-level gap (zero-minute day) inside `[window_start, window_end)`.
- Optionally record a per-symbol `sub_daily_gap_minutes` total so the tolerated
  absence is quantified, never hidden.
- Sub-daily gaps and any genuine daily gaps must flow into the artifact's gap
  metadata and into `regimes.coverage_complete` (a market/day genuinely absent
  stays a computed, visible fact — it is not smoothed away).

**Honest alternative outcome:** if, after switching to the daily gate, fewer than
4 of the 5 panel symbols are daily-contiguous over the required window, that is a
real finding about the archive and Ticket 17 stays unresolved — do **not** lower
`REQUIRED_MONTHS` or widen the tolerance to force a pass.

## Steps

1. **Confirm daily contiguity empirically (read-only).** Using the existing
   Ticket 46 resampling path (`resample_panel_minutes` / the `1m -> 1d` contract),
   compute, per panel symbol, whether `[2021-07-01, 2026-07-01)` is daily-contiguous
   (no zero-minute day). Record the count of passing symbols and any genuine daily
   gaps. This determines whether the ticket can reach resolution or ends as a
   recorded archive finding. Keep this a short offline probe, not a committed test.
2. **Add the declared daily-coverage gate (backend).** In
   `gridlab-studio/backend/panel_robustness_jobs.py`, replace the 1-minute
   `verified_ranges` window check with a daily-interval coverage check derived from
   the resampled daily buckets + gap metadata (admissible-day / zero-minute-day
   rule above). Preserve the existing fail-closed `ResolvedPanelSymbol(status=
   "INSUFFICIENT_COVERAGE", reason=...)` shape; only the *criterion* changes, and the
   reason string must state daily coverage, not 1-minute coverage. Do not touch the
   1-minute strict `verified_ranges` used by strict replay elsewhere.
3. **Carry gap facts through provenance.** Ensure tolerated sub-daily gaps and any
   genuine daily gaps appear in the artifact (e.g. per-symbol gap summary) and that
   `regimes.coverage_complete` continues to reflect genuine daily absence. Do not
   let the new tolerance silently set `coverage_complete = true`.
4. **Full-scale computation (once).** Run the real Ticket 46 durable job at declared
   `REQUIRED_MONTHS = 60` (proposed symbol `BTCEUR`) via
   `tools/run_ticket46_fullscale_verification.py` (or the shipped route). Capture the
   artifact to `analysis-reports/artifacts/` and record real wall-clock (the
   never-yet-run full computation). This is an evidence-producing run, **not** a unit
   test — it is out of the CI/test path.
5. **Evaluate Ticket 17's nine gates.** Check the computed artifact against each of
   Ticket 17's nine acceptance criteria (breadth ≥4/5 incl. proposed symbol; nine
   past-only regime cells + coverage; five adaptation states + no-chase/freeze;
   ≥5 positive cells + non-compensating concentration; flow-adjusted vs realized as
   separate gates; five adverse settings; combined stress + invariants; buy-and-hold
   attribution). Record pass/fail per criterion — a research finding, not a
   guaranteed pass.
6. **Resolve/record Ticket 17.** Update
   `.scratch/grid-trading-mvp-implementation/issues/17-prove-panel-regime-adverse-robustness.md`:
   check the criteria that are genuinely met, append an evidence-backed `## Answer`
   citing the artifact path, set its `Status`, and add a gist to the map's
   `## Decisions so far`. If gates fail on real data, record that honestly rather
   than forcing green.

## Acceptance criteria

- [x] Panel window eligibility is decided by a declared **daily** coverage gate,
      documented in the artifact/contract, not by 1-minute strict `verified_ranges`.
- [x] The gate admits a day with ≥1 official minute and treats a **zero-minute day**
      as a genuine daily gap; a window with any zero-minute day fails that symbol
      closed with a recorded daily-coverage reason.
- [x] Tolerated sub-daily gaps are quantified and visible in the artifact; genuine
      daily gaps flow into `regimes.coverage_complete` and are never smoothed away.
- [x] The 1-minute strict `verified_ranges` used by strict replay (Ticket 19) is
      unchanged.
- [x] A real declared-scale (`REQUIRED_MONTHS = 60`) run is executed once and its
      artifact + measured wall-clock are saved under `analysis-reports/artifacts/`.
- [x] Ticket 17's nine gates are evaluated against that artifact and each is recorded
      as met / not-met with evidence; Ticket 17 is resolved or its finding recorded.
- [x] If <4 of 5 panel symbols are daily-contiguous, the ticket records that archive
      finding and does **not** lower `REQUIRED_MONTHS` or widen tolerance to pass.
      (All 5 were daily-contiguous and admitted; no constant was lowered.)

## Test strategy (deliberately small and fast — no long runs)

Do **not** run the 60-month / ~2.6M-bar computation inside any test. Keep tests
unit-level and second-scale:

- One focused unit test for the daily-coverage gate over a **tiny synthetic**
  daily calendar: (a) a window with only sparse sub-daily gaps passes; (b) a window
  containing one zero-minute day fails closed with the daily-coverage reason;
  (c) the sub-daily gap total is reported. Use a small in-memory fixture, not the
  real archive.
- One assertion that the tolerated-but-present gaps do not set
  `coverage_complete = true` when a genuine daily gap exists.
- Reuse the existing fast fixture-substituted route tests in
  `gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py` for job
  lifecycle; add at most one small case if the gate's public signature changed.

Focused commands (only these; no baseline gate):

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py -q
```

The Step 4 full-scale run is evidence, produced by the run tool, and is reported in
the ticket Answer — it is not part of the test suite.

## Notes / guardrails

- Do not lower `REQUIRED_MONTHS`, `TRAIN_MONTHS`, `TEST_MONTHS`, or `ROLLING_FOLDS`.
- Do not cache the resampled daily series under the source partition identity
  (Ticket 46 already gives it a distinct identity — reuse that).
- `provenance.computed` still means every required section came from real
  execution, not that every regime cell is populated; calendar completeness stays a
  separate gate.
- Panel breadth stays on the canonical five-symbol `PANEL_SYMBOLS` (plus the
  proposed symbol when distinct), consistent with Ticket 46's recorded five-vs-ten
  decision.

## Update — 2026-08-24 (Step 1 feasibility confirmed) + concrete implementation design

**Step 1 result — the daily gate is feasible.** A rigorous, cheap manifest-only
probe (a month whose *total* missing minutes < 1440 cannot contain any fully-missing
day) over `[2021-07-01, 2026-07-01)` shows **all five** panel symbols
(`BTCEUR/ETHEUR/SOLEUR/XRPEUR/ADAEUR`) are daily-contiguous: zero absent months, no
month with ≥1440 missing minutes (worst = 271), so no possible zero-minute day.
Switching to the daily gate therefore admits ≥4/5 symbols and makes Ticket 17
evaluatable at declared 60-month scale.

**Concrete design (two localized edits in `gridlab-studio/backend/panel_robustness_jobs.py`;
nothing else changed).** Both the pre-flight admission gate *and* the resampler
currently over-reject at sub-daily granularity, so both must become interval-correct:

1. **Pre-flight admission (`resolve_panel_robustness_request`).** The window check must
   use the daily-analysis admission source — the dataset's `analysis_ranges` (downloaded
   official coverage, continuous), which is the descriptive-analysis rule at the correct
   interval — instead of the 1-minute strict `verified_ranges`. Use the repo-established
   idiom `dataset.get("analysis_ranges") or dataset.get("verified_ranges", [])` (already
   used in `studio_analysis.py`) so production uses `analysis_ranges` while existing
   fixtures that only set `verified_ranges` keep working. Keep the existing
   `INSUFFICIENT_COVERAGE` shape and the `required {REQUIRED_MONTHS}-month window` reason
   substring. **Do not** alter how strict `verified_ranges` are computed elsewhere.
2. **Resampler (`resample_panel_minutes`).** Today a non-final day with `< 1440` minutes
   is *dropped* and marked a missing bucket — so sparse-gap days vanish from the daily
   series. Fix: a daily bucket with **≥1** admitted minute emits a daily OHLCV bar
   (`open=first, high=max, low=min, close=last, volume=sum` over the minutes present);
   only a **zero-minute** day goes to `missing_bucket_starts`. Keep the trailing
   final-partial-bucket drop policy unchanged. Add, to the returned `calendar` dict only
   (never to the hashed `contract`/identity inputs), `sub_daily_gap_days` and
   `sub_daily_gap_minutes` so tolerated absence is quantified and visible, plus a
   `window_admission: "analysis-interval-coverage/v1"` marker. `coverage_complete =
   not missing_bucket_starts` is unchanged in formula and now correct (only zero-minute
   days count). Genuine daily gaps thus still fail closed downstream via the walk-forward
   calendar gate and `regimes.coverage_complete`.

Series/contract identities must stay byte-stable: only the non-hashed `calendar` output
grows. `gridlab/src/gridlab/research/panel_robustness.py` and the strict
`verified_ranges` machinery are **not** touched.

## Update — 2026-08-24 (Steps 2–3 implemented and verified)

Both localized edits landed in `gridlab-studio/backend/panel_robustness_jobs.py`
exactly as designed (implemented by a cheaper model, coordinator-reviewed):

- pre-flight admission now uses `analysis_ranges or verified_ranges`;
- `resample_panel_minutes` emits a daily bar for any day with ≥1 minute, flags only
  zero-minute days as `missing_bucket_starts`, and reports `sub_daily_gap_days` /
  `sub_daily_gap_minutes` / `window_admission` in the non-hashed `calendar` output.

Three behavioral (not shape-only) tests were added to
`gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py`:
partial-day-emits-with-gap-tracking, zero-minute-day-fails-closed, and
pre-flight-admission-uses-analysis_ranges (fragmented verified / continuous analysis →
all VERIFIED). Focused run: `7 passed, 5 deselected in 17.8s` (the 5 deselected are the
slower durable-job/real-loader cases; the worker separately ran the full module 12/12
green). Series/contract identities unchanged; strict `verified_ranges` and
`panel_robustness.py` untouched.

**Remaining (coordinator-owned, not yet done):** Step 4 the one real declared-scale
60-month evidence run (a minutes-long durable job, deliberately outside the test suite),
Step 5 the nine-gate evaluation against that artifact, and Step 6 the Ticket 17
resolution/finding. These are gated on explicit approval to perform the long run.

## Update — 2026-08-24 (full-scale run exposed a THIRD, deeper strict gate)

The approved full-scale run was executed (fresh DB `ticket49-fullscale.sqlite3`, output
`analysis-reports/artifacts/ticket49-fullscale-verification.json`, proposed `BTCEUR`,
window `2021-07-01 .. 2026-07-01`). It **failed closed** in ~3.3 s at data load:

```
ProductionArchiveError: requested range 2021-07-01T00:00:00+00:00 to
2026-07-01T00:00:00+00:00 is not fully covered by verified local partitions
```

Root cause (deeper than this ticket first assumed): the daily gate fixed the *pre-flight*
admission (`resolve_panel_robustness_request`), but `build_panel_robustness_base` still
loads minutes through the **shared strict snapshot contract**
`create_production_snapshot_manifest()` / `load_production_snapshot_candles()` in
`gridlab/src/gridlab/data/binance_panel.py`. That contract enforces **two** strict
conditions that Ticket 19 strict replay legitimately depends on and that must **not** be
weakened in place:

1. `_range_is_covered(verified_ranges, start, end)` — strict 1-minute verified continuity
   (fails on the same sub-daily gaps), and
2. `len(records) == int((end - start) / 60)` — full **minute-completeness**: every single
   1-minute candle must be present (no sub-daily gap tolerated at all).

So the panel path cannot reuse the strict replay snapshot loader. Resolving Ticket 17
requires a **parallel, analysis-tolerant panel snapshot path** in the canonical engine
data layer, with its **own dataset identity**, that:

- verifies partition manifests + checksums exactly as today (integrity preserved),
- admits the window by daily-analysis coverage (`analysis_ranges`), not strict
  `verified_ranges`,
- returns the official candles that exist in the range **without** the minute-complete
  assertion (sub-daily gaps allowed; the Ticket 49 resampler already turns them into
  daily bars and fails closed only on a genuine zero-minute day),
- is a distinct schema/identity (e.g. `gridlab.production-archive-analysis-snapshot.v1`)
  so it can never be mistaken for, or cached as, a strict replay snapshot.

The strict `create_production_snapshot_manifest` / `load_production_snapshot_candles`
and `verified_ranges` remain untouched for Ticket 19. `StudioProductionPanelRepository.
create_snapshot` (used only by the Ticket 46/49 panel job) switches to the new
analysis loader.

**Scope note:** this is larger and more provenance-sensitive than the original two-edit
gate swap — it adds a new canonical-engine dataset-identity path. The Steps 2–3 gate fix
already committed is still correct and necessary, but insufficient on its own. Step 4's
run is recorded here as the honest fail-closed evidence that surfaced the deeper gate;
the run must be repeated after the analysis loader lands.

## Delegation note

## Update — 2026-08-24 (analysis-tolerant engine snapshot path implemented and verified)

The parallel analysis-tolerant panel snapshot path is implemented and green.

Engine (`gridlab/src/gridlab/data/binance_panel.py`), added **beside** — never
replacing — the strict functions:

- `create_production_analysis_snapshot_manifest(...)` and
  `load_production_analysis_snapshot_candles(...)`, plus
  `ANALYSIS_SNAPSHOT_SCHEMA_VERSION = "gridlab.production-archive-analysis-snapshot.v1"`
  and a distinct normalization schema string.
- Admits the window via `analysis_ranges` (daily-analysis coverage), verifies every
  partition manifest + checksum exactly as strict does, but drops **only** the
  `len(records) == expected_minutes` minute-completeness assertion. Emits
  `admission = "daily-analysis-interval-coverage/v1"`, `candle_count`, and a
  `coverage.missing_minute_count`. Distinct schema/identity so it can never be
  cached as or confused with a strict replay snapshot.

Wiring: `service.py` re-exports both new names; `StudioProductionPanelRepository`
gains `create_analysis_snapshot` (strict `create_snapshot` untouched);
`build_panel_robustness_base` now loads via `create_analysis_snapshot` +
`load_production_analysis_snapshot_candles`.

Tests (small, behavioral, fast — no long runs):

- Engine: `test_analysis_snapshot_admits_checksum_verified_gaps_that_strict_replay_rejects`
  reuses the existing `PartialQualityArchiveClient` gapped-month fixture and proves the
  strict snapshot raises "not fully covered" while the analysis snapshot admits the same
  month, reports `missing_minute_count > 0`, and loads exactly `candle_count` candles
  (`< expected_minutes`). Focused run: `2 passed, 11 deselected`.
- Backend: focused job suite incl. the real-archive loader path passed `8 passed,
  4 deselected` after the snapshot swap — confirming the analysis loader works against
  the real on-disk archive.

Strict `create_production_snapshot_manifest` / `load_production_snapshot_candles` and
`verified_ranges` remain byte-for-byte unchanged for Ticket 19. Step 4 (the repeated
full-scale run) is now in progress with a fresh DB (`ticket49-fullscale-v2.sqlite3`).

## Update — 2026-08-24 (Step 4 full-scale run COMPLETED + Step 5 nine-gate evaluation)

The repeated full-scale run (fresh DB `ticket49-fullscale-v2.sqlite3`, proposed
`BTCEUR`, window `2021-07-01 .. 2026-07-01`, output
`analysis-reports/artifacts/ticket49-fullscale-verification.json`) **COMPLETED**
(job `status = COMPLETED`, no fail-closed). Measured wall clock:
**1281.0 s (~21.4 min)** — the first ever genuinely-computed full-scale panel run.

**The Ticket 17 blocker is closed.** `provenance.computed = true` and
`provenance.unverified_sections = []`. All five panel symbols
(`BTCEUR/ETHEUR/SOLEUR/XRPEUR/ADAEUR`) are `status = VERIFIED` over the full 60
months (`2021-07..2026-06`), each with its own dataset/configuration/execution
identity. The prior posture (`panel.symbol_results` in `unverified_sections`,
`computed = false`, Ticket 18 refusing eligibility) is resolved: the panel is now
real computed evidence. **This was the entire purpose of Ticket 49.**

**Step 5 — Ticket 17 nine-gate evaluation (evidence, not forced green):**

| # | Ticket 17 criterion | Result | Evidence |
|---|---|---|---|
| 1 | ≥4/5 symbols (incl. proposed) pass rolling **and** expanding breadth | **NOT MET** | `breadth_rule.symbols_passing = 0`, `passed = false`. All 5 have `expanding_passed = true` but `rolling_passed = false` (rolling requires *all* walk-forward gates to pass, not just positive folds). |
| 2 | Past-only trend/vol labels → nine cells, calendar coverage, reproducible threshold identities | **MET** | `regimes.observed_cells = 9`, `coverage_complete = true`, `classifier = past-only-trend-volatility/v1`, `threshold_identities` present. |
| 3 | Nine analytical cells distinct from five adaptation states | **MET** | `analytical_cells_separate_from_adaptation_states = true`, `states_are_separate_from_regime_cells = true`. |
| 4 | Five adaptation states + downtrend no-chase + uncertain-evidence freeze | **NOT MET** | 5 states present; `downtrend_no_chase.passed = true`; **`uncertain_evidence_freeze.passed = false`** (11 new-exposure intents in unclassifiable months). |
| 5 | ≥5 positive cells + positive sideways aggregate + adverse within risk + no cell dominates beyond limit | **NOT MET** | `gates.positive_regime_cells.actual = 3` (<5); `sideways_aggregate.passed = true`; `adverse_cells_within_risk = true`; **`concentration.passed = false`** (`max_symbol_share = 0.981 > 0.35`). |
| 6 | Flow-adjusted total result used; positive realized paired-cycle evidence a separate visible gate | **PARTIAL / NOT MET** | Structure present and separate; but `positive_realized_paired_cycle_evidence.value = -16.55` (negative, `cycles = 46`). Also see red flag below. |
| 7 | Five adverse settings cover fee, aggressive execution, participation/queue, latency, combined | **MET** | `stress.settings` len 5, `every_setting_changed_execution_path = true`, no settings without execution/result change. |
| 8 | Combined event-capable stress positive, no terminal stop, invariants preserved | **MET** | `stress.combined.positive = true`, `terminal_stop = false`, `within_risk = true`; all six `invariants.*.passed = true`. |
| 9 | Buy-and-hold / base-appreciation attribution visible | **MET** | `economics.buy_and_hold_base_appreciation` present (`attribution = benchmark_only`, explanatory note that base beta is not alpha). |

**Verdict:** 5 of 9 met (#2, #3, #7, #8, #9); 4 not met (#1, #4, #5, #6). Ticket 17
is now *computed and evaluatable* but **does not pass** on the real 60-month EUR
panel with the current default strategy configuration. Per the ticket contract,
this is recorded honestly and **no gate was weakened and no constant lowered** to
force a green result.

**Red flag (newly surfaced, out of Ticket 49 scope — recommend a new ticket).**
The per-symbol `flow_adjusted_return` / `expanding_return` magnitudes are
economically implausible: `ETHEUR 1.78e5`, `SOLEUR 2.36e16`, `XRPEUR 8.27e32`,
`ADAEUR 4.28e34`, and `economics.flow_adjusted_total_result.value = 4.36e34`
(while `stress.combined.flow_adjusted_total_result = 0.219` is sane). This points
to a compounding/overflow defect in the expanding/flow-adjusted aggregation in
`gridlab/src/gridlab/research/panel_robustness.py`, pre-existing and merely
*surfaced* by the first real computed run (Ticket 49 only changed data admission,
not any economic calculation). Because `expanding_passed = (expanding_return > 0)`
these inflated magnitudes still register as positive, so the economic-gate verdict
above is directionally informative but its *magnitudes* are untrustworthy until the
aggregation defect is fixed. The robust structural failures are independent of it:
`rolling_passed = false` for all 5, `positive_regime_cells = 3/9`,
`concentration = 0.981`, `uncertain_evidence_freeze` violated, and realized
paired-cycle evidence negative.

**Resolution.** Ticket 49's own scope — a declared daily-analysis coverage gate +
analysis-tolerant snapshot path that makes the panel computable at 60-month scale
without weakening strict replay — is **complete and verified**. Ticket 17 is now
unblocked for *provenance* and *evaluation*; its economic pass/fail is a recorded
research finding (does not pass, default config), and a follow-up ticket should fix
the flow-adjusted aggregation defect before the economic gates are re-judged.
