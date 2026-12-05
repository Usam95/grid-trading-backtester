# 129 — Bind real panel evidence to candidate decisions

**Type:** correctness / research integrity
**Status:** resolved
**Blocked by:** None
**Source:** analysis-reports/copilot-findings/2026-12-05-panel-evidence-review-e62362c.md (reviewed e62362c; later AGENTS.md changes do not fix these paths).

## Implementation protocol

Read AGENTS.md, CONTEXT-MAP.md, applicable domain contexts/ADRs and the complete source report. Reconfirm the finding against current main. Claim this ticket and rename the chat to the exact ticket number/title. Use a dedicated codex/ticket-NN-* branch/worktree from current main. Preserve user changes and copy required untracked issue/report files without overwriting existing files.

The main agent owns financial semantics, identity decisions, review, validation and integration. Luna workers may implement narrowly assigned work. Use small deterministic inputs and temporary databases. Do not access locked holdout values, mutate production archives/.studio, bypass capacity guards, run capacity qualification or large Search workloads. Do not weaken provenance, economic or eligibility gates.

Record exact focused verification commands/results and limitations in an Answer only after acceptance is met. Review the final diff and follow repository identity/commit rules. Do not run full baseline verification unless explicitly authorized or required by acceptance.

## Problem and scope

F1: app.py builds the project candidate envelope from singular data_window_contract, but panel_robustness.py emits per-symbol data_window_contracts. Ticket 16 strict snapshots and Ticket 17 daily analysis series also derive different dataset/execution identities. Repair the whole producer-to-decision contract; a key rename alone is insufficient. Read research_candidate_binding.py, research_candidate_decision.py, research_ticket16_producer.py, execution_identity.py, development_holdout.py and Tickets 102/113/118.

## Required behavior

Document the identity choice in an ADR before implementation. Preserve separate identities for actual strict and resampled records. Establish a backend-verified common candidate/source/calendar relationship plus each declared derivation; equality of unrelated series hashes is not meaningful. Never copy Ticket 16 hashes onto different Ticket 17 inputs merely to pass validation. Bind configuration, trial, project, search family, symbol, calendar and source provenance, and verify any claimed relationship against admitted inputs. Select the proposed symbol's contract explicitly; missing contracts fail closed. Version affected artifacts/cache identities so old incompatible evidence cannot be silently reinterpreted. Keep economic gates independently decisive and reasons accurate.

## Acceptance

- [x] Real producer artifact shape reaches the project candidate decision with a valid proposed-symbol contract.
- [x] A documented and implemented cross-ticket identity relationship is satisfiable for legitimate inputs and rejects mismatched trial/configuration/source/calendar/derivation inputs.
- [x] A bounded route integration test uses real reduced-scale Ticket 16 and Ticket 17 producer outputs and the real decide_search_candidates, without mocking the binding/decision under review. It proves absence of erroneous identity rejection; genuine economic failures may remain.
- [x] A controlled positive policy case proves the corrected binding can pass when all required gates pass; label synthetic economics honestly and do not claim production profitability.
- [x] Negative controls for wrong symbol, missing contract, changed source/calendar/configuration, and stale artifacts fail closed.
- [x] Run affected candidate route/policy and producer tests only; record exact commands. No full-scale panel or browser run is required unless UI behavior changes.

## Ownership and exclusions

Main agent decides the ADR and reviews all trust-boundary changes. Worker ownership may cover the adapter and focused integration tests after the contract is agreed. No Search capacity repair, Ticket 20 runtime authority, or legacy-route redesign. Coordinate app.py edits with Ticket 130.

## Answer

Resolved on `codex/ticket-129-bind-real-panel-evidence-to-candidate-decisions`.

- Documented distinct Ticket 16 strict 1-minute and Ticket 17 resampled daily identities in [ADR 002](../../../docs/adr/002-bind-distinct-development-evidence.md). Added a versioned per-symbol Ticket 17 analysis-input contract that records the admitted archive dataset, manifest, verified partitions, source snapshot, resampled-series identities, derivation, and calendar. Producer and request/cache identities were versioned so older artifacts are not silently reinterpreted.
- The candidate route now binds the selected trial/configuration to the proposed symbol's per-symbol contract and validates the shared source/calendar relationship plus each producer's own derivation. It keeps economic gates independent. Storage accepts the current Ticket 16 methodology v2 identity and nested development snapshot while preserving v1 and top-level snapshot compatibility.
- A reduced-scale integration test ran the real Ticket 16 and Ticket 17 producers, durable stores, and candidate decision handler. The real outputs were computed and the candidate route had no erroneous Ticket 16/17 identity rejection. It does not claim economic qualification or profitability; the controlled positive policy case uses explicitly synthetic economics. The fixture used development-only snapshots; no locked holdout values, production archive, production `.studio`, capacity guard, or large Search workload were used.

Focused verification (feature worktree `gridlab/src` and `gridlab-studio` were set on `PYTHONPATH`):

```text
python -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket129_real_ticket16_and_ticket17_reach_candidate_decision_route -q -p no:cacheprovider --tb=short
1 passed

python -m pytest gridlab-studio/tests/test_ticket60_candidate_decision_policy.py gridlab-studio/tests/test_ticket60_candidate_handoff_route.py::test_candidate_get_reports_preparation_readiness_from_resolved_backend_evidence gridlab-studio/tests/test_ticket60_ticket16_store.py -q -p no:cacheprovider --tb=short
30 passed

python -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket102_reduced_scale_panel_route_binds_different_real_configurations -q -p no:cacheprovider --tb=short
1 passed

python -m ruff check gridlab-studio/backend/app.py gridlab-studio/backend/panel_robustness_jobs.py gridlab-studio/backend/research_candidate_decision.py gridlab-studio/backend/studio_runs.py gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py gridlab-studio/tests/test_ticket60_candidate_decision_policy.py gridlab-studio/tests/test_ticket60_candidate_handoff_route.py gridlab-studio/tests/test_ticket60_ticket16_store.py
All checks passed.

git diff --check
Passed.
```

No complete baseline, full-scale panel, or browser verification was run, as excluded by the ticket.
