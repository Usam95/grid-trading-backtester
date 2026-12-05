# 131 — Disclose final development day gaps

**Type:** correctness / research integrity
**Status:** resolved
**Blocked by:** None
**Source:** analysis-reports/copilot-findings/2026-12-05-panel-evidence-review-e62362c.md (reviewed e62362c; later AGENTS.md changes do not fix these paths).

## Implementation protocol

Read AGENTS.md, CONTEXT-MAP.md, applicable domain contexts/ADRs and the complete source report. Reconfirm the finding against current main. Claim this ticket and rename the chat to the exact ticket number/title. Use a dedicated codex/ticket-NN-* branch/worktree from current main. Preserve user changes and copy required untracked issue/report files without overwriting existing files.

The main agent owns financial semantics, identity decisions, review, validation and integration. Luna workers may implement narrowly assigned work. Use small deterministic inputs and temporary databases. Do not access locked holdout values, mutate production archives/.studio, bypass capacity guards, run capacity qualification or large Search workloads. Do not weaken provenance, economic or eligibility gates.

Record exact focused verification commands/results and limitations in an Answer only after acceptance is met. Review the final diff and follow repository identity/commit rules. Do not run full baseline verification unless explicitly authorized or required by acceptance.

## Problem and scope

F3: resample_panel_minutes drops a final short day when bucket_start + bucket_size >= end. For an aligned development end this is missing data, not a window-truncated bucket. The drop is present in metadata, but sub-daily gap totals omit it and coverage can remain complete. Read Tickets 46/49/118, panel_robustness_jobs.py, development_holdout.py and panel calendar consumers.

## Required behavior

Distinguish a window ending inside a target bucket from an aligned window with missing source minutes. Apply Ticket 49 consistently: an aligned day with at least one admitted minute emits its daily bar and quantifies missing minutes; zero-minute days remain daily gaps. Preserve an explicitly declared trailing-window policy for genuine truncation and ensure dropped buckets are represented honestly in downstream calendar facts. Update derivation/cache identity policy versions when output semantics change; do not reuse old cached evidence under new semantics.

## Acceptance

- [x] An aligned final day with 1439 minutes and with one minute emits a bar and correct gap counts, just like a middle day.
- [x] A zero-minute final day remains a daily gap and cannot claim daily continuity.
- [x] A genuinely unaligned window follows its declared partial-bucket policy with visible, consistent expected/observed/dropped calendar facts.
- [x] Gap facts reach development and regime coverage consumers without relaxing strict replay requirements.
- [x] Determinism and versioned identity behavior are covered; previously cached artifacts are not silently upgraded.
- [x] Run focused resampler/calendar tests in test_ticket46_panel_robustness_jobs.py and directly affected development-contract tests using tiny synthetic records. No production computation required.

## Ownership and exclusions

Worker may own resampling and boundary tests. Main reviews the Ticket 49 policy interpretation and identity invalidation. Do not add a new sub-daily materiality threshold or change the research calendar/economic gates.

## Answer

Aligned windows now emit any final daily bar with at least one admitted minute and report its missing-minute count. Aligned zero-minute days remain missing daily buckets. A final bucket is dropped only when the requested end falls inside it under the declared `drop` policy, with expected, observed, and dropped facts retained.

The calendar reports its exact UTC window bounds. Development aggregate counts, sub-daily totals, and dropped-bucket facts are copied only when those bounds match the fold-derived development interval; per-bucket missing starts are filtered to development. Regime coverage carries the resulting development facts. Resampling identity advanced to contract `v3` / algorithm `v2`, and the panel-job code identity advanced to `v10`. Strict replay, calendar geometry, and economic gates were not changed.

Focused verification commands (run from the Ticket 131 feature worktree, using the repository venv):

```powershell
C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket101_development_holdout.py::test_ticket131_development_contract_preserves_calendar_gap_facts gridlab/tests/test_ticket101_development_holdout.py::test_ticket131_development_facts_do_not_inherit_holdout_calendar_quality gridlab/tests/test_ticket101_development_holdout.py::test_ticket113_split_does_not_read_or_return_locked_holdout_values -q
C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket131_aligned_final_day_with_minutes_is_emitted_and_gap_counted gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket131_aligned_zero_minute_final_day_remains_a_daily_gap gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket131_unaligned_empty_final_bucket_is_disclosed_as_dropped gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket46_gap_metadata_propagates_into_ticket17_regime_coverage gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket131_resampling_identity_invalidates_legacy_panel_cache gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket49_partial_day_emits_daily_bar_with_gap_tracking gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket49_zero_minute_day_fails_closed -q
C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket46_resampling_is_deterministic_and_has_its_own_identity -q
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m pytest gridlab/tests/test_ticket101_development_holdout.py -k 'not test_ticket101_holdout_only_mutation_preserves_ticket17_development_evidence' -q
C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m ruff check gridlab-studio/backend/panel_robustness_jobs.py gridlab/src/gridlab/research/development_holdout.py gridlab/src/gridlab/research/panel_robustness.py gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py gridlab/tests/test_ticket101_development_holdout.py
git diff --check
```

The first command passed 3 tests; the second passed 8; the deterministic resampler command passed 1; the filtered Ticket 101 module passed 12. The excluded `test_ticket101_holdout_only_mutation_preserves_ticket17_development_evidence` fails with its pre-existing `KeyError: 'walk_forward'`; this was reproduced on unchanged base `af5ae2b`. Ruff and `git diff --check` passed. Tests emitted existing FastAPI/Starlette/Pydantic deprecation and field-name warnings.

No production archive, locked holdout values, full baseline gate, capacity qualification, or large Search workload was run.
