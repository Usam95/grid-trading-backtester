# 113 — Preserve walk-forward parameter-selection and evaluation integrity

**Type:** research integrity / evidence provenance / candidate eligibility

**System topic:** Immutable distinction between frozen-configuration
development evaluation, fold-local parameter selection, independent
out-of-sample evidence, and locked promotion holdout.

**What to build:** Make the methodology used to select and evaluate each
candidate explicit, bind it to immutable evidence identities, and ensure
candidate and promotion gates accept only evidence that satisfies the declared
method. Implement genuine fold-local parameter selection wherever the accepted
methodology requires it; do not relabel a frozen-configuration evaluation as
walk-forward selection.

**Blocked by:** None. This ticket may proceed independently of Ticket 112.

**Blocks:** Ticket 60's workflow wherever independent fold-local
walk-forward evidence is required for candidate eligibility or decision
handoff.

**Status:** ready-for-agent

## Normative sources and current finding

Inspect the accepted requirements and evidence contracts in Tickets 16, 17,
18, 60, and 100–103 before changing behavior. Preserve their existing
research-only and holdout boundaries.

The current candidate-bound Ticket 17 producer receives a frozen Search
candidate. gridlab-studio/backend/research_candidate_binding.py:131-180
builds the bound request without a parameter space, and
gridlab/src/gridlab/research/panel_robustness.py:1012-1021 defaults
panel_space to an empty mapping. The resulting per-fold search has one empty
combination and evaluates the same frozen candidate in every fold.

The June 2025 Search range [2025-06-01, 2025-07-01) overlaps fold 8's
test interval [2025-04-01, 2025-07-01). Because that later-selected
configuration is also retrospectively applied to all earlier folds, all folds
are selection-exposed for claims of independent fold-local selection; fold 8
additionally has direct data overlap. This exposure must be represented in
evidence and eligibility decisions.

## Required methodology model

Explicitly distinguish and name these procedures in backend-owned evidence:

- Frozen-configuration historical evaluation.
- Fold-local parameter selection.
- Rolling walk-forward evaluation.
- Expanding-window sensitivity.
- Development Search.
- Independent out-of-sample evidence.
- Locked promotion holdout.

A frozen candidate can be evaluated across historical development folds for
sensitivity. That evidence does not establish that each fold independently
selected its candidate using only its own training window. Preserve both
procedures where they answer different legitimate research questions.

Where normative requirements in Tickets 16, 17, 18, or 60 require genuine
fold-local parameter selection, implement and verify that method. Selection
must use only the declared training window, with deterministic tie-breaking
and no access to subsequent test windows. A classification-only change is
insufficient where fold-local selection is required.

## Evidence identity and eligibility

- Bind methodology version, parameter space, deterministic selection policy,
  training-window identities, test-window identities, candidate configuration,
  development data, and selection-data exposure to immutable evidence.
- Keep rolling and expanding paths independently identified and evaluated.
- Record direct interval overlap and retrospective selection exposure
  separately; absence of direct overlap does not prove independent selection.
- Ensure candidate and promotion eligibility gates cannot consume frozen or
  selection-exposed evidence as if it were independently selected
  walk-forward evidence.
- Keep the locked holdout separate from development selection and evaluation.
  No training, search, tuning, candidate choice, or robustness procedure may
  read holdout values.
- Present the backend-owned classification and eligibility reason accurately in
  Studio; the browser must not infer the method from labels or recalculate
  exposure.

## Acceptance criteria

- [ ] Backend artifacts identify the evaluation/selection methodology and all
  training/test boundaries.
- [ ] Genuine fold-local selection is implemented wherever the normative
  methodology requires it, with deterministic results and exact boundary
  identities.
- [ ] Tests prove later-data mutation cannot alter an earlier fold's
  fold-locally selected candidate or evidence.
- [ ] Tests distinguish frozen-candidate sensitivity from independently
  selected walk-forward evidence, including retrospective selection exposure.
- [ ] Tests prove exposed or incorrectly classified evidence cannot satisfy
  each applicable candidate or promotion eligibility gate.
- [ ] Rolling and expanding-window results are independent, with no later test
  data entering an earlier training or selection step.
- [ ] Ticket 60 and Studio present the backend classification, overlap,
  exposure, and ineligibility reason accurately.
- [ ] Historical artifact requalification rules identify which artifacts and
  downstream decisions require rerun or explicit requalification.
- [ ] Existing 48-month development geometry, 24-month training windows,
  eight three-month test folds, and 12-month locked holdout are retained.
- [ ] No unfavorable test intervals are removed and no calendar is selectively
  changed based on observed returns.
- [ ] Tests and verification use deterministic reduced data; no real holdout
  values are accessed.

## Non-goals

- Do not treat frozen-config fold evaluation as independent fold-local
  selection.
- Do not change the declared development geometry to improve observed returns.
- Do not access or expose the locked promotion holdout.
- Do not change profitability thresholds or imply that passing research gates
  establishes future profitability or trading authority.

## Branch, commit, and completion

- Integration base: codex/regime-aware-research-studio-migration
- Feature branch: codex/ticket-113-candidate-walk-forward-selection-boundary
- Required commit subject:
  fix(research): distinguish frozen folds from fold-local selection

Resolve this ticket only after the methodology contracts, gate behavior,
historical artifact handling, and focused tests are verified. Record exact
evidence identities, verification commands, warnings, commit SHA, and
integration status.
