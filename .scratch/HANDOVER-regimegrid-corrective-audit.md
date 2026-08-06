# Handover: Regime-aware Adaptive Grid Lab — corrective audit (in progress)

Session interrupted for laptop restart. Read this fully before continuing.
Do NOT trust any prior "epic complete" sign-off — an independent review found
real semantic defects, most now fixed and verified, but **one fix is
in-progress and unverified** (see "Immediate next step" below).

## Role / instructions in effect

You are the senior orchestrator (architect/reviewer/verification owner) for a
corrective audit of the already-"complete" Regime-aware Adaptive Grid Lab
epic (`.scratch/regime-aware-adaptive-grid-lab/`). Original epic implementation
was done by a background agent; a follow-up corrective-audit pass (7 tickets,
FIX-01..FIX-07) was delegated to GPT-5.4-mini agents and independently
verified by the orchestrating Claude session. **Never trust agent self-reports
of "all tests pass"** — this session caught two instances of GPT-5.4-mini
reporting an implausible cached "75 passed, 2 skipped" for a 500-600+ test
suite. Always re-run tests yourself.

The user's most recent instructions (last message before this handover)
requested a **second corrective pass** on top of FIX-01..07, using this
explicit phased plan (Phases 1-7) — this is the current active task:

1. Phase 1: establish current state (git status, ticket status, run focused
   tests) — **DONE**, see below.
2. Phase 2: fix the `range_lookback_bars` defect — **IN PROGRESS, code fix
   applied, test NOT YET WRITTEN, NOT YET VERIFIED.**
3. Phase 3: fix all new quality findings (formatting/lint/typing) — **DONE**
   in the prior sub-session, needs re-verification after Phase 2 edit.
4. Phase 4: audit guarded-transition semantics (cancel_all/late-fill/cooldown
   clock) — **NOT STARTED in this pass** (was covered by FIX-05 previously,
   user wants a fresh independent audit).
5. Phase 5: audit provenance/evidence semantics — **NOT STARTED in this pass**
   (was covered by FIX-04 previously, user wants fresh independent audit).
6. Phase 6: audit Grid Lab UI integration (all config fields exposed/wired) —
   **NOT STARTED.**
7. Phase 7: full verification (`tools/verify_baseline.py` + frontend
   typecheck/test/build/test:browser) — **NOT STARTED in this pass.**

Final deliverable required: a merge-ready / not-merge-ready audit report in
the exact format requested (files changed, confirmed defects, fixed defects,
tests added, exact commands+results, baseline result, risks, blockers in
priority order, recommended next action). **Do not commit or merge.**

The user explicitly asked to use **GPT-5.4-mini or Haiku** as the
implementation sub-agents for this pass too (I — the orchestrator — remain
responsible for reviewing every diff/test independently).

## Confirmed defect found THIS session (Phase 2, suspected issue A)

**Confirmed real.** File:
`gridlab/src/gridlab/strategy/policies/regime_aware.py`,
`RegimeAwareTransitionPolicy.prepare_run()`.

Before fix, it had:
```python
roll_window = closes[-100:]
```//hardcoded, ignoring `self.regime.range_lookback_bars` entirely. The
configured `range_lookback_bars` was only used to gate the warm-up bar index
inside `RollingRange.compute()` (in `strategy/policies/range.py`), but the
actual min/max values placed into `candle.extra["roll_low"/"roll_high"]` were
always computed over a fixed last-100-closes window regardless of the
configured lookback. This means changing `range_lookback_bars` in Grid Lab
UI/config had **no effect on the actual computed range** except at the exact
boundary (100 bars) — a real violation of Phase 2's requirements ("configured
lookback is the single source of truth").

### Fix applied (already edited, NOT yet test-verified)

In `regime_aware.py`, changed:
```python
closes: list[float] = []
for candle, snapshot in zip(candles, self.snapshots):
    closes.append(float(candle.close))
    roll_window = closes[-100:]
```
to:
```python
closes: list[float] = []
lookback = max(1, self.regime.range_lookback_bars)
for candle, snapshot in zip(candles, self.snapshots):
    closes.append(float(candle.close))
    roll_window = closes[-lookback:]
```
This is a one-line-effective fix (plus one new local variable). It makes the
per-bar rolling window respect the configured value, matching the legacy
`facade.py:_enrich_indicators` pattern (`df["close"].rolling(gc.lookback,
min_periods=1)`) which was used as the reference implementation for parity.

**This fix is applied but has NOT been:**
- Verified with the existing targeted tests (`test_ticket47_adaptive_grid.py`,
  `test_ticket15_guarded_epoch_transition.py`, `test_ticket11_regime_config.py`)
- Covered by a NEW behavior test proving the defect existed and is fixed (the
  Phase 2 instructions explicitly require 5 categories of behavior tests, none
  written yet — see "Required tests for Phase 2" below)
- Checked for ripple effects on other regime-aware tests that might have been
  implicitly relying on the old hardcoded 100-bar window (e.g.
  `test_ticket15_guarded_epoch_transition.py` builds ~103-candle scenarios;
  verify this still passes since 100-bar behavior only changes when
  `range_lookback_bars != 100`, and the test's default is unclear — MUST
  check `_regime_grid()` helper in that test file, which does NOT explicitly
  set `range_lookback_bars`, so it uses the default of 100 — should be
  unaffected, but confirm by actually running it)

## Required tests for Phase 2 (write these next, in
`gridlab/tests/test_ticket47_adaptive_grid.py` or a new
`test_ticket_range_lookback_bars.py` — check which existing file already
tests `RollingRange`/regime-aware range behavior before creating a new file)

1. Two otherwise-identical runs with different `range_lookback_bars` (e.g. 20
   vs 60) over the same crafted candle series must produce **materially
   different** `roll_low`/`roll_high` (or effective range bounds) at the same
   bar index. Use a candle series with a clear price trend/swing so a 20-bar
   window and 60-bar window diverge measurably.
2. The calculation must use only candles at or before the current bar (no
   look-ahead) — assert that appending future candles after bar N does not
   change the roll_low/roll_high already computed for bar N (a "future
   candles don't leak backward" test, similar to the existing
   `test_ticket47_adaptive_grid.py` pattern at lines ~130-136).
3. Preview and replay must produce the same effective range configuration and
   initial candidate range for the same config+data — check whether Grid Lab
   has a distinct "preview" code path (likely
   `gridlab-studio/backend/gridlab_runs.py` or `app.py`'s grid-preview
   endpoint) vs the replay/backtest path, and confirm both call through
   `RegimeAwareTransitionPolicy`/`GridStrategy.for_config` (see
   `gridlab/src/gridlab/strategy/grid.py::for_config`, which already shares
   ATR period between engine and regime for the `range_policy == "atr"`
   branch per FIX-06 — verify the "rolling" branch has equivalent parity now
   that this fix is in).
4. Changing `range_lookback_bars` must change **execution evidence** (not
   just metadata) where the data makes that possible — e.g. assert that the
   grid's actual lower/upper bounds (via `build_candidate_grid` or a full
   engine run's evidence) differ between two configs with different lookback
   values on suitable data.
5. Invalid lookback values must fail validation — this already exists:
   `RegimeAdaptationConfig.__post_init__` raises `ValueError` for
   `range_lookback_bars < 1` or non-integer values, and
   `test_ticket11_regime_config.py` lines 92-93 already test this
   (`{"range_lookback_bars": 0}` and `{"range_lookback_bars": 1.5}` both
   listed as invalid-config cases) — just confirm this test still passes, no
   new test needed for this sub-point.

## State reference (from Phase 1, already gathered)

`git status --short` (abbreviated — full list was captured, re-run if
needed):
- Modified (tracked): `gridlab-studio/backend/app.py`,
  `gridlab-studio/backend/schemas.py`, `gridlab-studio/backend/studio_runs.py`,
  `gridlab-studio/frontend-typed-dist/index.html` (+ deleted/added JS asset
  bundle), `gridlab-studio/frontend-typed/openapi.json`,
  `gridlab-studio/frontend-typed/src/App.test.tsx`,
  `gridlab-studio/frontend-typed/src/App.tsx`,
  `gridlab-studio/frontend-typed/src/api/schema.d.ts`,
  `gridlab-studio/frontend-typed/src/research/api.ts`,
  `gridlab-studio/frontend-typed/src/research/port.ts`,
  `gridlab/src/gridlab/config/__init__.py`,
  `gridlab/src/gridlab/config/models.py`,
  `gridlab/src/gridlab/engine/engine.py`,
  `gridlab/src/gridlab/indicators/__init__.py`,
  `gridlab/src/gridlab/strategy/grid.py`
- Untracked (new epic files + scratch artifacts): `.scratch/baseline_final3.txt`,
  `.scratch/baseline_final3_err.txt`, `.scratch/codex-audit-targeted.txt`,
  `.scratch/fullsuite_final.txt`, `.scratch/fullsuite_final_err.txt`,
  `.scratch/measure_static.json`, `.scratch/mypy_full.txt`,
  `.scratch/regime-aware-adaptive-grid-lab/` (epic ticket package),
  `.scratch/studio_manual.txt`, `.scratch/studio_manual_err.txt`,
  `docs/domain/trading-engine/regime-aware-adaptive-grid-lab.md`,
  `gridlab-studio/backend/gridlab_runs.py`,
  `gridlab-studio/frontend-typed-dist/assets/index-BQzv0H4m.js`,
  `gridlab-studio/frontend-typed/src/GridLabAnalysis.test.tsx`,
  `gridlab-studio/frontend-typed/src/GridLabComparison.test.tsx`,
  `gridlab-studio/frontend-typed/src/GridLabPanel.test.tsx`,
  `gridlab-studio/frontend-typed/src/gridlab/` (dir),
  `gridlab-studio/frontend-typed/tests/browser/ticket-12-grid-lab-shell.spec.ts`,
  `gridlab-studio/frontend-typed/tests/browser/ticket-17-gridlab-analysis.spec.ts`,
  `gridlab-studio/frontend-typed/tests/browser/ticket-17-gridlab-comparison.spec.ts`,
  `gridlab-studio/tests/test_ticket10_gridlab_dataset_readiness.py`,
  `gridlab-studio/tests/test_ticket11_regime_configuration_contract.py`,
  `gridlab-studio/tests/test_ticket16_gridlab_evidence.py`,
  `gridlab/src/gridlab/config/regime.py`,
  `gridlab/src/gridlab/indicators/regime.py`,
  `gridlab/src/gridlab/strategy/policies/regime_aware.py`,
  `gridlab/src/gridlab/strategy/regime_transition.py`,
  `gridlab/tests/test_ticket11_regime_config.py`,
  `gridlab/tests/test_ticket13_regime_snapshot.py`,
  `gridlab/tests/test_ticket14_regime_transition.py`,
  `gridlab/tests/test_ticket15_guarded_epoch_transition.py`
  (there is more — re-run `git status --short` to get the exhaustive list,
  it was truncated at 60 lines / 47 total when last captured)
- Current HEAD: `31ef4be Add adaptive grid experiment audit` (this is the
  base commit; all epic + corrective-audit work is uncommitted working-tree
  changes on top of it — **do not commit**)

### Prior corrective-audit-pass status (FIX-01..FIX-07) — all previously
verified complete by the orchestrating session, via independent diff review
and independent full-suite re-runs (not trusting agent self-reports):

| Ticket | Status | Summary |
|---|---|---|
| FIX-01 | done | bar-based gate config (`persistence_bars`, `minimum_epoch_age_bars`, `cooldown_bars`) + explicit `_last_transition_activated_bar` cooldown clock |
| FIX-02 | done | classifier configurability (fast/slow EMA, RSI, ADX, ATR, volatility percentile fields) + real enter/exit hysteresis |
| FIX-03 | done | split `material_change_frac` into `minimum_center_shift_atr` / `minimum_range_width_change_fraction` (OR-policy) |
| FIX-04 | done | provenance semantics: `computed` derives from genuine run-completion, not `bool(transition_evidence)` |
| FIX-05 | done | guarded-transition hardening: late-fill/reconciliation evidence refreshed at activation, not just at request time |
| FIX-06 | done | `range_lookback_bars` field added + ATR-period sharing between engine/classifier (BUT see the NEW defect found this session — FIX-06 added the *field* and the *warm-up gating* but did NOT actually route the configured value into the rolling-window calculation itself; that gap is exactly what Phase 2 of this new pass is fixing) |
| FIX-07 | done | economic-warning documentation, generated-artifact regeneration, doc consolidation |

Also from that prior pass: one scope violation was caught and reverted
(FIX-06's unauthorized `ledger.py` epsilon widening, confirmed non-load-bearing
and discarded via `git stash push`+`git stash drop`), and one
architecture-gate violation was found+fixed directly (frozenset/tuple pattern
in `gridlab/src/gridlab/config/regime.py` — `_VALID_RANGE_POLICIES` /
`_VALID_ACTIONS` must use `frozenset((...))` with a **tuple** literal
argument, not `frozenset({...})` with a set literal, or
`tools/check_architecture.py`'s AST-based mutable-global checker still flags
it).

## Quality-baseline fixes already applied THIS session (before the Phase
1-7 restart request), covering "Phase 3" of the new instructions

These were done and verified via `check_quality_baseline.py --static` (which
diffs current ruff-format/ruff-check/mypy findings against
`quality-baseline.json`'s frozen allowlist — **only NEW findings not in the
baseline cause failure**, so this is a ratchet, not a full clean-tree
requirement):

1. Ran `ruff format` on 7 flagged files: `gridlab-studio/backend/app.py`,
   `gridlab_runs.py`, `studio_runs.py`,
   `gridlab/src/gridlab/config/regime.py`,
   `gridlab/src/gridlab/indicators/regime.py`,
   `gridlab/src/gridlab/strategy/policies/regime_aware.py`,
   `gridlab/src/gridlab/strategy/regime_transition.py`.
2. Ran `ruff check --fix` to remove unused imports (F401) across `app.py`,
   `gridlab_runs.py`, `engine.py`, `grid.py`, `regime_aware.py`.
3. Manually fixed 2 F841 (unused-variable) findings in
   `gridlab/src/gridlab/engine/engine.py`:
   - Removed unused `avail_base = 0.0`/`avail_base = ledger.long_qty - ...`
     assignments in `make_account()` (lines ~124/131) — was dead, never read.
   - Removed unused `first_high = not down_bar` in `match_resting()`
     (line ~285) — was a dead comment-only assignment, replaced with a plain
     comment.
4. Fixed mypy findings in `gridlab/src/gridlab/indicators/regime.py`:
   - Added `current_high is not None and current_low is not None` to the
     `if valid and current_close is not None:` guard (was causing
     `Optional[float]` arithmetic errors on lines 119/123/124/128/129/130).
   - Added explicit `list[RegimeState]` annotation + `cast(...)` on the
     `candidates` list-comprehension (was inferring `list[str]` incompatible
     with the `Literal[...]` `RegimeState` type) — added `cast` to the
     `typing` import.
5. Fixed mypy no-redef findings in `gridlab/src/gridlab/strategy/grid.py`:
   - Moved the `range_policy: RangePolicy` / `spacing: SpacingPolicy` type
     annotations to their FIRST assignment (inside the
     `adaptation_mode == "regime_aware"` branch) and removed the redundant
     re-annotations at their second assignment sites (inside the legacy
     `gc.adaptive` branch) — mypy was complaining about the same variable name
     being annotated twice in two different branches of the same function.
6. Fixed 12 mypy arg-type findings across `gridlab-studio/backend/app.py`
   and `gridlab_runs.py` (both had ad-hoc `dict[str, Any]` literals being
   passed where a typed Pydantic model was expected — e.g.
   `GridLabDatasetSelectionResponse(dataset={...}, ...)` instead of
   `GridLabDatasetSelectionResponse(dataset=SynchronizedProductionDatasetEvidence.model_validate({...}), ...)`).
   Also **removed a duplicated `/api/studio/configuration` endpoint body** in
   `app.py` that had re-implemented `build_gridlab_studio_configuration()`
   inline instead of calling the already-imported shared helper from
   `gridlab_runs.py` — replaced with a one-line call, which also fixed the
   `RegimeAdaptationConfig`-unused-import finding. Added missing imports
   (`Literal`, `cast`, `StudioVerifiedRange`, `SynchronizedProductionDatasetEvidence`,
   `DatasetBrowserResponse`, `GridLabArchiveSyncGuidance`,
   `RegimeConfigurationPresentation`) to both files as needed.

**Verified after these fixes (before the Phase 2 range-lookback edit was
applied):**
- `ruff format --check` on all 7 originally-flagged files: clean (0 files
  need reformatting)
- `ruff check` on all 7 files: `All checks passed!`
- `mypy` (with the exact flags `check_quality_baseline.py` uses:
  `--no-incremental --explicit-package-bases --check-untyped-defs
  --ignore-missing-imports --show-error-codes --no-error-summary`) on
  `grid.py` + `regime.py` (indicators): clean, 0 errors
- `mypy` on `app.py` + `gridlab_runs.py`: clean, 0 errors
- **`python tools/check_quality_baseline.py --static` → "static quality
  baseline accepted"** (this is the authoritative ratchet check — it passed
  cleanly with ZERO new findings across formatting/lint/typing)
- `python tools/check_architecture.py` →
  `architecture baseline accepted: dependency_cycles=0, forbidden_imports=0,
  process_global_mutable_trading_state=0`
- Targeted regime tests re-run after quality fixes:
  `pytest gridlab/tests/ -k "regime" -q` → all passed (63 dots, no failures)

**⚠️ IMPORTANT: none of the quality-gate re-verification above was re-run
AFTER the Phase-2 `regime_aware.py` range-lookback edit applied in this same
turn.** That edit is small and mechanically safe (one new local variable,
uses an already-imported/available attribute), but it MUST be re-verified:
run `ruff format --check`, `ruff check`, and the targeted `mypy` command on
`gridlab/src/gridlab/strategy/policies/regime_aware.py` before relying on the
"quality baseline clean" claim above being still accurate.

## Environment / infra notes learned this session (still relevant)

- **Full backend suite (`gridlab/tests/ gridlab-studio/tests/ -q`) takes
  ~30-45 minutes (500-600+ tests).** Always run via a backgrounded
  `Start-Process ... -RedirectStandardOutput ... -PassThru`, poll with
  `Get-Content -Tail` every 300-500s, and confirm 100% completion by absence
  of `F` failure markers in the pytest dot-progress output (only `.` pass and
  `s` skip should appear). Do NOT trust a sub-agent's self-reported pass
  count for this suite — verified twice this session that GPT-5.4-mini
  reports a bogus cached "75 passed, 2 skipped" regardless of actual state.
- **`gridlab-studio/.studio/playwright.sqlite3`** is a git-ignored,
  disposable Playwright browser-test fixture DB (NOT real operator `.studio`
  state). It grows unboundedly across repeated `pnpm run test:browser`
  invocations in a long session and can bloat past 285MB, which slows FastAPI
  backend startup (via `SqliteStudioRunStore`'s resume-on-startup queries)
  past Playwright's fixed 30s `webServer` timeout in `playwright.config.ts`.
  **User has already explicitly approved deleting this specific file once**
  in this session when it caused browser-test timeouts — if it recurs, this
  precedent may apply again, but do NOT generalize it to other `.studio`
  paths without fresh explicit user confirmation, per AGENTS.md's caution
  against deleting `.studio` state.
- **`tools/check_architecture.py`'s mutable-global AST checker** requires
  `frozenset((...))` with a **tuple literal** argument for module-level
  "constant" collections — `frozenset({...})` with a nested set literal is
  STILL flagged as mutable because the checker recursively inspects the call
  argument's AST node type, not just the outer call. This is a non-obvious
  quirk; don't "fix" a similar violation with a naive `frozenset({...})`.
- **`tools/check_quality_baseline.py --static`** is a ratchet against
  `quality-baseline.json` (top-level keys: `schema_version`, `scope`,
  `checks` → `formatting`/`lint`/`typing`/`coverage`, each a list of allowed
  `path` (formatting) or `path:line:code` (lint/typing) strings). Only
  findings NOT already in that allowlist cause failure — this means
  pre-existing findings in untouched files are fine; only NEW findings in
  changed files matter. Use `--measure-static` to dump current findings as
  JSON for diffing against the baseline file yourself (this is how the
  triage in this session was done — see `.scratch/measure_static.json`,
  though note that file's contents predate the Phase-2 edit and the
  already-applied Phase-3 fixes, so it's stale; regenerate before relying on
  it again).
- Vendored frontend toolchain (Node/pnpm) must be put on PATH manually,
  PATH does not persist across separate powershell tool invocations:
  ```powershell
  $env:Path='C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\node-v24.14.0-win-x64;'+$env:Path
  & 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\pnpm-portable.cmd' run <script>
  ```

## Immediate next step for the new session

1. Re-read this file fully, then re-confirm current state:
   ```powershell
   cd C:\Users\W4TV5V8\PROJECTS\Codex\backtester
   git status --short
   git diff -- gridlab/src/gridlab/strategy/policies/regime_aware.py
   ```
   Confirm the `lookback = max(1, self.regime.range_lookback_bars)` /
   `roll_window = closes[-lookback:]` edit described above is still present
   (it should be, since it's an uncommitted working-tree edit and nothing
   should have reverted it).

2. Re-verify quality gates on the touched file after the Phase-2 edit:
   ```powershell
   .\.venv\Scripts\python.exe -m ruff format --check gridlab/src/gridlab/strategy/policies/regime_aware.py
   .\.venv\Scripts\python.exe -m ruff check gridlab/src/gridlab/strategy/policies/regime_aware.py
   .\.venv\Scripts\python.exe -m mypy --no-incremental --explicit-package-bases --check-untyped-defs --ignore-missing-imports --show-error-codes --no-error-summary gridlab/src/gridlab/strategy/policies/regime_aware.py
   ```

3. Run the existing targeted regime/adaptive-grid tests to make sure the
   Phase-2 edit didn't break anything:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket47_adaptive_grid.py gridlab/tests/test_ticket15_guarded_epoch_transition.py gridlab/tests/test_ticket11_regime_config.py gridlab/tests/test_ticket13_regime_snapshot.py gridlab/tests/test_ticket14_regime_transition.py -q
   ```

4. Write the 4 new behavior tests listed under "Required tests for Phase 2"
   above (point 5 already exists, skip it). Prefer adding to
   `gridlab/tests/test_ticket47_adaptive_grid.py` if it already has
   `RollingRange`/regime-aware fixtures, otherwise create a new
   `gridlab/tests/test_regimegrid_range_lookback.py` — check
   `docs/agents/issue-tracker.md` naming conventions first.

5. Once Phase 2 is fully verified (code fix + new tests passing + quality
   gates clean), proceed to Phases 3 (re-verify quality baseline still
   clean after test additions), 4, 5, 6, 7 exactly as specified in the
   Phase 1-7 instructions reproduced at the top of this file. The full
   original phase text (with all sub-bullets) is preserved in the most
   recent user message in the conversation this session was continuing —
   if that context is not available in the new session, ask the user to
   re-paste the Phase 1-7 instructions, since this handover summarizes but
   does not verbatim-reproduce every sub-bullet (especially Phases 4-6's
   long invariant/test lists).

6. Remember: **do not commit, merge, or push**. Final deliverable is an
   audit report only, in the format the user specified (files changed /
   confirmed defects / fixed defects / tests added / exact commands+results /
   baseline result / risks / merge-ready or not / blockers in priority order
   / recommended next action).

7. Clean up `.scratch/*.txt` scratch/log files
   (`baseline_final3*.txt`, `fullsuite_final*.txt`, `mypy_full.txt`,
   `measure_static.json`, `studio_manual*.txt`, `codex-audit-targeted.txt`)
   once the final baseline run is confirmed clean and no longer needed for
   reference — but keep this handover file until the task is fully closed
   out, and keep `.scratch/regime-aware-adaptive-grid-lab/` (the actual
   ticket package, not a scratch log).

## Validation addendum — 2026-08-06

The new session independently revalidated the corrective scope against the
actual working tree. The lookback implementation is functionally correct:
`regime_aware.py` uses the configured `range_lookback_bars`, `grid.py` passes
that value into `RollingRange`, and configuration validation rejects values
below one or non-integral values.

Verified commands and results:

- `pytest gridlab/tests/test_regimegrid_range_lookback.py gridlab/tests/test_ticket15_guarded_epoch_transition.py -q` — 17 passed.
- `pytest gridlab-studio/tests/test_phase5_provenance_audit.py -q` — 3 passed, with two existing Pydantic field-shadowing warnings.
- Frontend `typecheck` and `test` — typecheck passed; 57 tests passed.
- `ruff format --check` and `ruff check` on the key touched Python files — clean.
- Targeted `mypy` on `regime_aware.py` — clean.

Corrections to earlier claims:

- `test_preview_and_replay_share_the_same_effective_range` proves parity
  between the replay-produced first epoch and a direct policy helper call; it
  does not exercise a separate preview route.
- `test_changing_lookback_changes_actual_grid_execution_evidence` proves that
  lookback-dependent `roll_low`/`roll_high` evidence differs; it does not
  assert different downstream orders, epochs, or fills.
- The Phase 5 provenance contract is sound and has route/job coverage in
  `test_ticket16_gridlab_evidence.py`; the dedicated Phase 5 audit file is
  helper-level coverage only.

The frontend mode-label fix is present in source and generated output, and the
frontend unit/typecheck gates pass. However, the working tree contains many
uncommitted files beyond this corrective scope, and the generated dist tree
shows an old chunk deleted alongside a new untracked chunk. No merge or commit
should be considered ready until ownership of those changes and the generated-
artifact policy are explicitly resolved. The combined backend evidence command
exceeded the 120-second command limit in this session, so no fresh full-suite
result is claimed here.

## Verification record — 2026-08-06 continuation

The later attached agent report was checked against the live checkout. The
following claims are independently confirmed:

- The focused engine/regime group (`range_lookback`, guarded epochs, adaptive
  grid, configuration, snapshots, and transitions) passed completely.
- The backend evidence group (`ticket16`, Phase 5 provenance, dataset
  readiness, and configuration contract) passed **23/23**.
- Backend warnings are pre-existing FastAPI/httpx deprecations and Pydantic
  field-shadow warnings.

The attached report's fresh full-suite result is not independently accepted:
its process log and exit code are not present in the current checkout. The
repository therefore remains merge-gated pending a reproducible full baseline
run and human review of the uncommitted epic scope.
