# 143 — Use the declared Search selection metric

Type: correctness / Studio workflow
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

Missing median quarterly return fails closed instead of falling back to total return; evidence identifies the selection metric.

## Acceptance criteria

- [x] Missing median quarterly return fails closed instead of falling back to total return; evidence identifies the selection metric.
- [x] No stage silently substitutes total return when median quarterly return is missing.
- [x] A test with materially different metric values proves selection uses only the declared policy metric.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Boundaries

Findings: B3. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Search ranking and plateau qualification now use only `median_quarterly_return`.
Trials with no median metric are excluded from ranking; a plateau seed or neighbor
without the metric cannot qualify. New parameter-search policies record
`median_quarterly_return/v1` in the versioned Search family policy, and Results
exposes that identity. Legacy Search families display that the metric was not
recorded instead of implying a selection metric.

Focused verification passed:

- `pytest gridlab-studio/tests/test_ticket78_staged_search.py -q -k 'search_ranking_uses_only_declared_median_metric_and_excludes_missing_values or plateau_does_not_fall_back_to_total_return_when_median_is_missing or search_policy_records_the_versioned_selection_metric_identity'` — 3 passed. The ranking fixture uses opposing median and total returns and excludes a missing-median trial; the plateau fixture covers missing neighbor and seed metrics.
- `pytest gridlab-studio/tests/test_ticket57_results_workspace.py -q -k search_results_summary_records_selection_metric_identity` — 1 passed, including new and legacy summary identities.
- Research V2 `vitest run src/components/ResultsWorkspace.test.tsx -t 'selection metric' --config vitest-ticket143.config.ts --maxWorkers=1 --pool=vmThreads` — 2 passed.
- `pnpm run typecheck` passed in both `frontend-research-v2` and `frontend-typed`.
- `git diff --cached --check` passed.

These are deterministic fixture and contract checks; they do not establish
economic qualification. No production Search job or worker was run, and the
capacity guard remains fail-closed. OpenAPI regeneration also synchronized two
existing finalist-reachability descriptions from the authoritative backend
schema; those documentation-only updates do not change behavior.
