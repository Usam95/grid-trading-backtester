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

**Status:** resolved and locally integrated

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

- [x] Backend artifacts identify the evaluation/selection methodology and all
  training/test boundaries.
- [x] Genuine fold-local selection is implemented wherever the normative
  methodology requires it, with deterministic results and exact boundary
  identities.
- [x] Tests prove later-data mutation cannot alter an earlier fold's
  fold-locally selected candidate or evidence.
- [x] Tests distinguish frozen-candidate sensitivity from independently
  selected walk-forward evidence, including retrospective selection exposure.
- [x] Tests prove exposed or incorrectly classified evidence cannot satisfy
  each applicable candidate or promotion eligibility gate.
- [x] Rolling and expanding-window results are independent, with no later test
  data entering an earlier training or selection step.
- [x] The backend supplies Ticket 60 with the classification, overlap,
  exposure, and ineligibility reason; Studio Results renders these backend
  fields accurately. Ticket 60's Candidates workflow remains its own work.
- [x] Historical artifact requalification rules identify which artifacts and
  downstream decisions require rerun or explicit requalification.
- [x] Existing 48-month development geometry, 24-month training windows,
  eight three-month test folds, and 12-month locked holdout are retained.
- [x] No unfavorable test intervals are removed and no calendar is selectively
  changed based on observed returns.
- [x] Tests and verification use deterministic reduced data; no real holdout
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

## Answer

### Implementation and integration

Implemented on `codex/ticket-113-candidate-walk-forward-selection-boundary`.
Implementation commit: `2a65cf7b9ef24f2934630c123a6625436862fd2b`
(`fix(research): distinguish frozen folds from fold-local selection`). The
confirmed integration base `e2dba3af9e13aa627b6985c7d6a7d958e867d46f` was
merged into the feature branch without rewriting history at
`b07874d8a2c17deee922a6bd61518472a942f60d`. The Ticket 113 feature commit has
not been merged back into `codex/regime-aware-research-studio-migration`.
Ticket 112 remains resolved at `095d9c8f7108b1c950557599f0376d97901f5e64`;
Ticket 59 remains resolved and was not changed.

Backend evidence now distinguishes frozen-configuration historical evaluation,
fold-local parameter selection, rolling walk-forward evaluation, expanding
sensitivity, Development Search, independent out-of-sample evidence, and the
locked promotion holdout. Methodology, candidate space and selection policy,
candidate configuration, Search and development identities, per-fold train/test
range identities, direct overlap, and retrospective selection exposure are
bound to immutable identities. Ticket 17 receives the Search-bound candidate
pool and performs deterministic fold-local selection. Ticket 18 and promotion
package gates revalidate methodology and exposure; historical version-1 freezes
cannot be evaluated or prepared into new packages, while historical packages
remain readable but cannot advance through preparation, sealing, transfer, or
admission. Studio renders the backend classification and reason.

The 48-month development range, 24-month rolling training window, eight
three-month test folds, and separate 12-month locked holdout remain unchanged.
No thresholds or calendar intervals were changed based on returns, no online
runtime behavior or trading authority changed, and no holdout values were read,
replayed, or exposed.

### Deterministic evidence identities

These are identities from reduced synthetic regression fixtures, not production
archive artifacts. The Ticket 16 boundary fixture binds Search family
`search-family:2025-06`, request `search-request:2025-06`, dataset
`search-dataset:2025-06`, and range `search-range:2025-06` for
`[2025-06-01, 2025-07-01)`. Its walk-forward artifact is
`sha256:bbc5064a282f605916979395910b263a45f79408caa2d82b347876f5bede679f`,
report `sha256:f66b19bbca5f0ef60e2e4cd8f3d079a631b370ca2a6e48f988ed0efeb1ee8e13`,
development dataset `sha256:ed7e9ee2a4c7daddfeca0f9d2b68b56a986e40de2a04c0af5decb4c5e9df4321`,
methodology `walk-forward-methodology/v1:59b7f5d4acac47aa505e38aad36e2528d148d6613c905c541626adcb5bdf2d94`,
candidate space `candidate-space/v2:c4d13d2a276828ebe38dc3a5c90ab83f8a5df88c3caebf5c0b982fe15eac5194`,
and selection policy
`fold-selection-policy/v1:1d41d71c1240058d7efffd871f1461a8e3cd8542128b634ee9869e3f7d4c4344`.
Its rolling, expanding, and frozen-sensitivity path identities are respectively
`walk-forward-path/v2:aa9828b8fe8390f9b7c7322facdbd6a1560f024633422018adb8786e726fddeb`,
`walk-forward-path/v2:e443efb7846383baf6644bf93993ccadee4ec9d5588cb2456d754cfe26b085df`,
and
`walk-forward-path/v2:3e3db01c809f62e915517cfc7b1160bae64de7636cced31fa2398becc8694d97`.
The first fold decision identity is
`fold-local-selection-decision/v1:1146617a563dc74b7ac6ecfd9ed007a163dff50ab62a422d694004f81cdabef2`.
That fold trains on `[2021-07-01, 2023-07-01)` and tests on
`[2023-07-01, 2023-10-01)`. Its training data/range identities are
`walk-forward-training-data/v1:ea5b8cd323efd3d974020305f66973b6e0431d6e9724d29e4dcb7ba61d60157e`
and
`walk-forward-training-range/v1:485e299ff1cd3f628ff8af1c0b9cd110220e83d858ed710d40d348c8bfacbabb`;
its test data/range identities are
`walk-forward-test-data/v1:311dd09b8cb5807b73e735579af4ca36318d936ef0cd22a69dec31f86064e1b8`
and
`walk-forward-test-range/v1:8d36df6369d9fc5cb2c51f866db253e00d80aa577da594fee70435f1cce5a5f5`.
This fixture reports one direct overlap at fold 8 and retrospective selection
exposure on all eight frozen-candidate folds, while the independent rolling
selection uses only its own past training records. The holdout remains
`NOT_EVALUATED`, with `values_read=false` and `values_exposed=false`.

The Search-bound Ticket 17 producer fixture produces artifact
`sha256:3fc616dce4b3b510aff76e59748bfd5184bedb8845d8b797cd966ce86012004d`,
report `sha256:1e516da026394a171051ead5457b3f8388f5185f146d384120bebb992e89e665`,
development dataset
`sha256:06f67004f3c748facff073aa6021a23a15ed16c4cdf43480111debd50ad6c146`,
methodology
`walk-forward-methodology/v1:e2b17e01fd9308327b39f0b80b52ae1b606c29abd36e02fa51dc204b745f7a19`,
candidate space `candidate-space/v2:833e1e7927889af0dbd966d340c44c1ef6a676ef62a681d468f172f7f0a8f446`,
and selection policy
`fold-selection-policy/v1:201bf54fe511ec17cb1b297c223a4c7fcbbc7e4f2f1fd056da6581b555f8e74c`.
Its rolling, expanding, and frozen path identities are respectively
`walk-forward-path/v2:62282c6e6873e9c1709dd422ad522073d853316a3c84c1dd3bbda4e320dcffe8`,
`walk-forward-path/v2:d9fb66755fb94f7cd3b126f60a334018df15a4666dae6dcaef585c5fd1495ea9`,
and
`walk-forward-path/v2:8429ae27a30ef8f69e847ac8b6664727f4f61590622df61437a08c3e2d354c9d`.
The upstream Search identities are family `search-family-59`, request
`search-request-59`, dataset `search-dataset-59`, range `search-range-59`,
parameter space `search-space-59`, and candidate set `search-candidates-59`;
the Search interval is `[2019-11-01, 2020-01-01)` and its selected engine
configuration identity is `search-selected-engine-config`. The first fold
decision identity is
`fold-local-selection-decision/v1:f9b891d96878c62710a0c8876aa1a93c046bbff9608cacfb757c63d17c00297f`;
it trains on `[2016-01-01, 2018-01-01)` and tests on
`[2018-01-01, 2018-04-01)`. Training data/range identities are
`walk-forward-training-data/v1:cfe050603aee28ae37e31bcf50adc046fc5378846b42918a9864b640af2ba011`
and
`walk-forward-training-range/v1:6ded1b6826ca777d28f08ff2766ff2ad2b9820a5eb5235ae1f51ee0d0682c381`;
test data/range identities are
`walk-forward-test-data/v1:a09e986a4f4e9d3032c73d1b14aa38e7688e6ce3556f9f9b033dd655a1cd0d4c`
and
`walk-forward-test-range/v1:9ad05680da5110f5fa198468e3886baff9bcd56161082cb4e351d8da54f3e9df`.
For its two-candidate Search pool, independent rolling evidence is eligible;
the frozen sensitivity path records one direct overlap and retrospective
exposure across all eight folds.

### Focused verification

- `python -m pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket18_candidate_selection.py gridlab/tests/test_ticket20_holdout_package.py gridlab/tests/test_ticket103_atomic_holdout.py gridlab/tests/test_ticket17_panel_robustness.py::test_ticket113_ticket17_uses_search_bound_candidates_for_fold_local_selection gridlab-studio/tests/test_ticket59_candidate_evidence.py::test_candidate_evidence_projects_separate_walk_forward_paths_and_attribution gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py::test_ticket59_panel_input_never_snapshots_ready_locked_holdout -q` — 84 passed after merging the integration base.
- In `frontend-typed`, `pnpm exec vitest run src/App.test.tsx` — 51 passed.
- In `frontend-research-v2`, `pnpm exec vitest run src/components/ResultsWorkspace.test.tsx` — 24 passed, including the backend classification and ineligibility-reason presentation.
- In both frontend packages, `pnpm exec tsc -b --pretty false` with vendored Node 24.14.0 — passed.
- `git diff --check` — passed.

### Warnings and historical requalification

The full Ticket 59 evidence module was stopped during its slower route-level
portion; the changed projection and holdout-safe input tests passed in the
focused run above. The existing Ticket 18 candidate-selection API stress test
was attempted twice and interrupted after more than three minutes, so it is not
reported as passing; the Ticket 18 selector/gate unit tests and promotion
package lifecycle tests did pass. Backend verification emits existing
Starlette/httpx, Pydantic `schema`, and FastAPI `on_event` warnings. The typed
Studio tests emit jsdom `scrollTo` notices. The V2 unit test needed permission
for Vite's temporary config bundle under `node_modules/.vite-temp`; its rerun
passed and left no tracked output. Git emitted CRLF-conversion warnings for
Python source files. The declared `pnpm run typecheck` wrapper could not be used
because installed pnpm/Node versions differ from the pinned versions and the
restricted network prevented Corepack from fetching pnpm 11.9; the local
TypeScript build command passed under vendored Node 24.14.0. PowerShell also
printed a FileSystem-provider initialization warning before commands; it did
not affect their results.

Historical Ticket 16/17 artifacts without the new methodology, exact boundary,
Search-pool, candidate-configuration, and exposure identities remain
descriptive sensitivity evidence. They must not be relabeled as independent
fold-local evidence. Re-run Ticket 16 and Ticket 17 from the declared
development data under the new producer/cache identities, then rerun Ticket 18
eligibility on those exact artifacts and rebuild any unconsumed Ticket 20
candidate handoff/package. Historical version-1 freezes/packages remain
readable according to their compatibility contract but cannot advance into a
new promotion lifecycle; consumed holdout packages remain immutable and must
not be reopened or evaluated. Ticket 114's separate historical audit-summary
question remains outside this ticket.

### Final integration closeout (2026-12-03)

The production Search-bound request uses the complete normalized non-empty
strategy parameter space and a deterministic candidate pool in
`research_candidate_binding.py`; the durable worker passes it to the Ticket 17
producer. Each rolling fold ranks the candidates using only its 24-month
training slice, applies the selected configuration to the subsequent three-month
test, and seals the policy, candidate space, train/test identities, calibration,
decision, and independent/frozen exposure in the Ticket 16 artifact. The Ticket
17 panel retains a named projection and source artifact reference, binds the
development Search family and candidate execution, and the Ticket 18/20 gates
validate the full upstream artifacts. Expanding sensitivity and frozen-candidate
history remain separate paths. Default and cross-symbol price calibration now
uses the first observation of each eligible rolling training window, including
for unbound multi-candidate panels. This establishes a reachable backend
independent-selection producer; Ticket 60 still must implement authoritative
project-scoped retrieval and decision presentation.

Focused final checks: 68 selected Python tests passed across Ticket 16,
Ticket 17's deterministic producer, Ticket 18, Ticket 20, and the affected
Ticket 59 backend seams. The Ticket 17 test also proved that mutating the
discarded first quarter leaves all later rolling fold records unchanged and
that a wrong price-calibration ratio fails the specific methodology check.
ResultsWorkspace Vitest passed 24/24 after the label correction. Independent
Standards and Spec reviews reported no remaining material Ticket 113 findings.
The full Ticket 18 API stress test and full Ticket 59 evidence module remain
interrupted, not passing claims; the final bounded Ticket 59 module run was
stopped at its slower route portion after the focused functions passed. The
reduced Search-bound producer test uses a deterministic scorer stub and one
symbol; it does not claim full-panel economic qualification. No holdout values
were read. PowerShell profile, Starlette/httpx, Pydantic, FastAPI, Git CRLF,
and Vite temporary-file permission warnings remain as described above.

Initial implementation commit `2a65cf7b9ef24f2934630c123a6625436862fd2b`,
feature documentation commit `13b7a4b4447365469a07157322e5f4e6ebe4a72f`,
final integrity commit `1a0caf7`, and local integration merge
`201fb11d2729a26b452fc655fafcdece5e8abea6` preserve the integrated
Ticket 112 baseline. Ticket 60's only outstanding declared blocker is Ticket
58; Ticket 114 retains the separate historical holdout question. Historical
Ticket 16/17 evidence and unconsumed Ticket 18/20 decisions need the
requalification sequence above before independent-selection claims.
