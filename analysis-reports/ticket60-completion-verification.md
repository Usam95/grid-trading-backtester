# Ticket 60 completion verification — 2026-12-04

Ticket 60 is accepted as a software workflow. The closing feature is
`codex/ticket-60-candidate-handoff-continuation`; its original Ticket 60 history
is included, and research integration `34dd76e` is an ancestor. The target is
`codex/regime-aware-research-studio-migration`, followed by Ticket 61.

## Accepted behavior

- Complete-family review resolves exact standalone Ticket 16, sealed Ticket 17,
  compatible benchmark, methodology, invariant and economic evidence.
- Failed hard gates exclude candidates before deterministic ranking. Ranking
  uses actual rolling execution metrics and best-return anchored equivalence
  bands. The UI displays backend ordering, group explanations and DSR evidence.
- Reviewed cross-research inspection history is metadata-only, append-only,
  identity-bound and freshness-checked across durable sources. Unknown history
  stays unknown; the CLI requires explicit review rather than assuming it away.
- Selection preserves the full alternatives, rationale, policies and evidence
  identities. Immutable reads verify stored content digests.
- Preparation requires the canonical configured Ticket 103 authority and exact,
  checksum-verified source metadata. Authority locking and Studio transaction
  revalidation prevent concurrent consumption or evidence changes from being
  silently accepted. Refresh and retry restore the same immutable manifest.
- Generic lifecycle updates cannot grant selection or handoff authority.

The positive browser source is explicitly **synthetic upstream evidence**.
Policy, routes, registry, lifecycle store and Studio persistence are real.
No production inspection attestation or qualified candidate was created.
The resulting test manifest is **DEVELOPMENT_ONLY**, preparation-only, with
runtime authority false. No holdout evaluation, package admission, Paper,
Testnet or live start occurred. Ticket 114 still marks Ticket 118's reserved
`[2026-02-01, 2026-12-01)` interval exposed.

## Validation

| Check | Result |
| --- | --- |
| All `test_ticket60*.py` modules in engine and Studio tests | **141 passed**, 6 existing warnings, final consolidated run |
| Existing Ticket 52 project API contract | **9 passed** |
| Canonical Ticket 103 atomic holdout compatibility | **32 passed** |
| Dedicated `playwright.ticket60.config.ts` | **2 passed**, including selection/refresh and immutable handoff; no SQLite cleanup error |
| Affected V2 project browser contract | **1 passed**; hidden authority-bearing states and forged update refusal |
| Affected Classic Ticket 52 browser contract | **1 passed**; verified-endpoint refusal |
| Focused candidate/ranking policy | **16 passed** |
| Focused archive/lifecycle/registry/record/route checkpoint | **76 passed**; includes scoped archive verification and real target checksum corruption |
| Engine and Ticket 117 integration checkpoint | **49 passed** |
| V2 contract generation, typecheck and build | Passed |
| V2 full unit run | 126 passed, 1 obsolete calendar-copy assertion failed; corrected assertion's full module then **30 passed** |
| Classic contract generation, typecheck and build | Passed |
| Ruff and focused strict mypy on new modules | Passed |
| `git diff --check` | Passed |

The final consolidated Python command used the repository-owned locked venv:

```powershell
$ticket60Targets = @(rg --files gridlab-studio/tests gridlab/tests | Where-Object { $_ -match '[/\\]test_ticket60[^/\\]*\.py$' })
.\.venv\Scripts\python.exe -m pytest -o addopts='' @ticket60Targets -q --junitxml=.artifacts/ticket60-focused-final.xml
```

Other exact commands included:

```text
python tools/verify_baseline.py
python tools/check_architecture.py
python tools/check_quality_baseline.py --static
python tools/verify_frontend.py
python -m pytest -n 2 --dist loadfile --cov=gridlab --cov=gridlab-studio --cov-branch --cov-report=json:.artifacts/coverage.json --durations=10 tests/baseline gridlab/tests gridlab-studio/tests
pnpm exec playwright test --config playwright.ticket60.config.ts
pnpm exec playwright test tests/browser/research-v2-shell.spec.ts --grep "creates, navigates, refreshes, and reopens a durable backend project"
pnpm exec playwright test tests/browser/ticket-52-research-projects.spec.ts
pnpm exec vitest run src/components/ResultsWorkspace.test.tsx --configLoader runner
```

Python/API/browser commands requiring local sockets ran outside the sandbox.
Node 24.14.0, pnpm 11.9.0, uv 0.11.16 and the locked Python 3.12.10 environment
were used. Root-local logs/XML are retained under ignored `.artifacts/`.

## Repository-wide limitations — no complete-gate pass

The authorized complete gate was run once. Lock check, locked sync and version
contract passed. It stopped at architecture. New Ticket 60 architecture findings
were fixed and that component was rerun; the only remaining findings reproduce
on unchanged integration `34dd76e`:

- `gridlab.research.methodology -> panel_robustness -> walk_forward` cycle.
- `gridlab.execution.exchange_rules._INCREMENT_EPSILON` global-state finding.

Static quality was compared with the unchanged integration checkout. Both trees
have 59 formatting, 9 lint and 249 typing findings against the frozen baseline.
No new Ticket 60 findings remain. The comparator's one line-mapping ambiguity
was manually verified: the existing `int(row[0])` error at integration
`studio_runs.py:2103` is the same expression at continuation line 2410 after
formatting and inserted code. No baseline ratchet was changed.

The downstream full Python run was attempted separately and interrupted at
about 49%, with failures observed and **no complete result or coverage claim**.
Stack inspection established both workers were waiting inside real
`OfficialBinanceArchiveClient.content_length` network requests, from
`test_ticket46_panel_job_cancellation_and_resume_are_durable` and
`test_overlapping_acquisition_reuses_active_job` in Ticket 53. They were stopped;
no orphaned workers remained. The interrupted run's other failures were not
fully triaged and must not be presented as proven inherited failures.

The wider browser/unit runs also remain non-green:

- V2 normal browser run: 7 passed, 7 failed, 1 skipped. Its Ticket 60-related
  lifecycle assertion was corrected and passed in isolation. Other failures
  involved duplicate alerts/stale-revision selectors, unavailable Data archive
  fixtures, and Ticket 59's empty-project assumption. The dedicated positive
  Ticket 60 suite was verified separately.
- Classic unit run: 98 passed, 1 failed, in the unchanged GridLab reattachment
  form-divergence test.
- Classic browser run: 14 passed, 5 failed, 3 skipped. Its Ticket 60-related
  authority-message assertion was corrected and passed in isolation. Remaining
  failures concern the legacy root-page expectation, Ticket 10 preview,
  Ticket 12 layout and Ticket 47 adaptive-grid flow.

Ticket 60 acceptance therefore does not certify repository-wide release
readiness. Ticket 61 must prove migration parity before route retirement/main
cutover; these wider findings remain visible inputs to that decision.
Existing Pydantic schema-shadow and FastAPI/Starlette deprecation warnings remain.

## Integration and preservation

Merge the reviewed continuation with `--no-ff` from the dedicated research
integration worktree. Preserve the older Ticket 60 worktree's staged component
test; it was not reset or overwritten. Generated build output and Vite emitted
configuration are excluded from the closing commit. Main, production datasets,
Studio state, runtime/Azure work and historical commits are not cleaned up here.
Ticket 58's resolved/integrated status remains authoritative.

## Exact Ticket 60 file inventory relative to integration

This includes the original feature commits and continuation, excluding disposable
build output. The closing Git diff is authoritative.

- `.scratch/grid-trading-mvp-implementation/issues/60-candidate-decision-handoff.md`
- `.scratch/grid-trading-mvp-implementation/map.md`
- `analysis-reports/ticket60-alternative-holdout-source-investigation.md`
- `analysis-reports/ticket60-completion-verification.md`
- `analysis/validation-and-promotion-spec.md`
- `gridlab-studio/backend/app.py`
- `gridlab-studio/backend/archive_inventory.py`
- `gridlab-studio/backend/research_artifacts.py`
- `gridlab-studio/backend/research_candidate_decision.py`
- `gridlab-studio/backend/research_candidate_dsr.py`
- `gridlab-studio/backend/research_candidate_gate_view.py`
- `gridlab-studio/backend/research_candidate_handoff.py`
- `gridlab-studio/backend/research_candidate_metrics.py`
- `gridlab-studio/backend/research_candidate_ranking.py`
- `gridlab-studio/backend/research_holdout_lifecycle.py`
- `gridlab-studio/backend/research_performance_exposure.py`
- `gridlab-studio/backend/research_performance_exposure_inventory.py`
- `gridlab-studio/backend/research_performance_exposure_registry.py`
- `gridlab-studio/backend/research_performance_exposure_service.py`
- `gridlab-studio/backend/research_ticket16_binding.py`
- `gridlab-studio/backend/research_ticket16_producer.py`
- `gridlab-studio/backend/research_ticket16_worker.py`
- `gridlab-studio/backend/schemas.py`
- `gridlab-studio/backend/studio_runs.py`
- `gridlab-studio/docs/candidate-decisions.md`
- `gridlab-studio/frontend-research-v2/README.md`
- `gridlab-studio/frontend-research-v2/openapi.json`
- `gridlab-studio/frontend-research-v2/package.json`
- `gridlab-studio/frontend-research-v2/playwright.config.ts`
- `gridlab-studio/frontend-research-v2/playwright.ticket60.config.ts`
- `gridlab-studio/frontend-research-v2/src/App.test.tsx`
- `gridlab-studio/frontend-research-v2/src/api/schema.d.ts`
- `gridlab-studio/frontend-research-v2/src/components/CandidatesWorkspace.test.tsx`
- `gridlab-studio/frontend-research-v2/src/components/CandidatesWorkspace.tsx`
- `gridlab-studio/frontend-research-v2/src/components/ManageProjectDialog.tsx`
- `gridlab-studio/frontend-research-v2/src/components/ProjectWorkspace.tsx`
- `gridlab-studio/frontend-research-v2/src/components/ResultsWorkspace.test.tsx`
- `gridlab-studio/frontend-research-v2/src/research/candidates.ts`
- `gridlab-studio/frontend-research-v2/src/research/client.test.ts`
- `gridlab-studio/frontend-research-v2/src/research/client.ts`
- `gridlab-studio/frontend-research-v2/src/research/port.ts`
- `gridlab-studio/frontend-research-v2/tests/browser/research-v2-shell.spec.ts`
- `gridlab-studio/frontend-research-v2/tests/browser/run-ticket60-test-server.py`
- `gridlab-studio/frontend-research-v2/tests/browser/ticket-60-candidate-handoff.spec.ts`
- `gridlab-studio/frontend-research-v2/tests/browser/ticket-60-selection-persistence.spec.ts`
- `gridlab-studio/frontend-research-v2/tests/browser/ticket60_test_adapter.py`
- `gridlab-studio/frontend-typed/openapi.json`
- `gridlab-studio/frontend-typed/src/api/schema.d.ts`
- `gridlab-studio/frontend-typed/tests/browser/ticket-52-research-projects.spec.ts`
- `gridlab-studio/tests/test_ticket116_archive_inventory.py`
- `gridlab-studio/tests/test_ticket52_research_projects.py`
- `gridlab-studio/tests/test_ticket60_candidate_atomic_store.py`
- `gridlab-studio/tests/test_ticket60_candidate_decision_policy.py`
- `gridlab-studio/tests/test_ticket60_candidate_dsr.py`
- `gridlab-studio/tests/test_ticket60_candidate_gate_view.py`
- `gridlab-studio/tests/test_ticket60_candidate_handoff_policy.py`
- `gridlab-studio/tests/test_ticket60_candidate_handoff_route.py`
- `gridlab-studio/tests/test_ticket60_candidate_metrics.py`
- `gridlab-studio/tests/test_ticket60_candidate_ranking.py`
- `gridlab-studio/tests/test_ticket60_candidate_record_store.py`
- `gridlab-studio/tests/test_ticket60_candidate_review_route.py`
- `gridlab-studio/tests/test_ticket60_holdout_lifecycle.py`
- `gridlab-studio/tests/test_ticket60_inspection_record_validation.py`
- `gridlab-studio/tests/test_ticket60_performance_exposure.py`
- `gridlab-studio/tests/test_ticket60_performance_exposure_inventory.py`
- `gridlab-studio/tests/test_ticket60_ticket16_binding.py`
- `gridlab-studio/tests/test_ticket60_ticket16_jobs.py`
- `gridlab-studio/tests/test_ticket60_ticket16_producer.py`
- `gridlab-studio/tests/test_ticket60_ticket16_store.py`
- `gridlab-studio/tests/test_ticket60_ticket16_worker.py`
- `gridlab/src/gridlab/api/facade.py`
- `gridlab/src/gridlab/engine/engine.py`
- `gridlab/src/gridlab/research/holdout_package.py`
- `gridlab/src/gridlab/research/walk_forward.py`
- `gridlab/tests/test_engine.py`
- `gridlab/tests/test_ticket60_daily_flow_returns.py`
- `tools/inspect_ticket60_exposure.py`
