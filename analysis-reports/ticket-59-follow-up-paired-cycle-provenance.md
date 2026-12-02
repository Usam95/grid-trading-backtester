# Ticket 59 Follow-up — Paired-Cycle Provenance and Research Integrity

**Investigation date:** 2026-12-02
**Status:** Findings persisted; approved follow-ups 112 and 113 created. Ticket
114 is a separate proposal awaiting human approval. No production
implementation was performed in this investigation.

## Executive findings

Ticket 59's comparison behavior is correct and fail-closed. The two real Search
candidates have run-level computed provenance, but their paired_cycles
sections are explicitly unverified and unavailable because the accepted sell
order price differs from the canonical paired-order obligation price after
venue tick quantization. Exact identity checks are the correct contract;
relaxing them would turn a real order-contract mismatch into unverified
economics that look computed.

The inspection isolated the mismatch to paired_price. Rung, quantity, and
grid-plan epoch identities matched during the exact trial replays. A separate
three-candle reference-engine reproduction shows one completed cycle with
exchange rules disabled and the expected fail-closed unavailable state with
exchange rules enabled. The durable reproduction is
analysis-reports/ticket-59-paired-cycle-price-binding-repro.py.

The Search artifacts also carry dirty-source provenance, independently
preventing portable reuse and a compatible comparison. Both conditions must be
resolved before a new clean-source Search can qualify for Compare. Ticket 112
owns venue-valid paired-price consistency; Ticket 59 remains resolved.

The candidate-bound Ticket 17 producer evaluates the same frozen Search
configuration across its folds because its request has no parameter space.
The June 2025 Search also overlaps fold 8's test window. The direct overlap is
one month, but every historical fold is selection-exposed for an independent
fold-selection claim when the later-selected candidate is retrospectively
applied across the folds. Ticket 113 owns truthful methodology classification
and genuine fold-local selection where the accepted methodology requires it.

Tickets 49–51 consumed the full [2021-07-01, 2026-07-01) interval. Ticket 101
already owns the rule that historical Ticket 16–18 evidence and Ticket 20
decisions using that window require requalification. Tickets 101 and 103 do
not enforce historical holdout novelty. Ticket 114 proposes a separate
metadata-based correction and awaits human approval.

No locked-holdout values were accessed.

## Repository and execution identity

The investigation checkout was a clean detached worktree at
8e488b65ae40e3fa0958f048e62997edac004ff2. The corresponding integration
branch is codex/regime-aware-research-studio-migration. Ticket 59's
implementation commit 4ec7db50cbfd10c21aede3a059433fe7c6d4c3ac and merge
commit d5579ee8055b72ae05519ff1f11b59563d018315 are ancestors of this
integration head.

Ticket 103's implementation commit
142b02c13f04ee3a27674ffa2b8120187c060e15 is also an ancestor of the
integration head. The feature branch name recorded in Ticket 103's Answer was
not merged as a branch ref; its implementation commit is integrated. The map
has been corrected to distinguish those facts.

The Ticket 59 Search SQLite database was inspected read-only at
C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.tools\worktrees\ticket59\gridlab-studio\.studio\ticket59-e2e-v4-801c4771ddef4e82aaf661d1c4696b2a.sqlite3.
Its durable lifecycle record for Search job
58f436ea-03e0-4054-8009-a2d836141e1f is COMPLETED / SEALED, with
holdout_exposed = false and two immutable trial-result bindings. The separate
mutable job payload row still says RUNNING / FINALIST_REPLAY, while the
lifecycle row says COMPLETED / SEALED at
2026-12-02T09:26:34.935175+00:00. The sealed lifecycle and result bindings
are the evidence used here. The current store merges lifecycle status into
summary reads and uses the lifecycle table for restart decisions; the older
mutable payload snapshot is not treated as the terminal job status. See
list_research_search_job_summaries and list_research_search_job_statuses in
gridlab-studio/backend/studio_runs.py.

The Search request was bounded to [2025-06-01, 2025-07-01) for BTCEUR and
tested grid.levels values 8 and 10 with trial budget 2 and seed 4104. Both
trials used dataset identity
2dd4db84c82efc4c8ad51c918e9e98ad1a0e10190f5b675071ea057e93c30b2e and range
identity
998547e5b713743866b9d33f6e15f621fbf4c35e11669384327d32bb5c6c07f2.

| Trial | Search configuration identity | Effective engine configuration identity | Result identity | Artifact identity |
| --- | --- | --- | --- | --- |
| 0, 8 levels | research-config/v1:sha256:e46e13a77f86b29a1ccf2a4d43865a0b0c1f8dc1bb0f72993df9f3c2c4217b13 | gridlab-effective/v1:sha256:3263a7cbe2f1e06e16683de41842f5b480e8a02af6a8372f890aa224f322eb91 | research-result:sha256:e34f5edc23ba32a41e84ec58675d75b735ee23a5a33a8764ee217ff28082fbd4 | research-artifact:14724f462950415cf6c4bc08ccd427c181d9ea5e416d840439e3857fbf4b5a43 |
| 1, 10 levels | research-config/v1:sha256:197721c245b210846641315b96e6ffe74f0543ed163ce9ec2786cbd675d087c4 | gridlab-effective/v1:sha256:b8b6a48df1650ce7a4c20b06bcd14e2fca922f06150734627e73bef5700b6bda | research-result:sha256:ca96e91995bf7bed3be639da8c59e4224e26e3ed651f71d883191246f3e3172c | research-artifact:8b4b4dd4a8d13ddca9f2f75ac9bf76c808b973ad24a6e5b9b9d9dd3276d87e96 |

Both bindings identify engine gridlab-engine/1.0.0 and build
gridlab-studio-backend/1.0.0. The Search source provenance was:

- Execution identity: sha256:0712696496bee26578189c86f2d6dfa4ba09471629585e7098e415fbe489aae8
- Source revision: 86d9191c897954c2dcb2d5574ed95df44752c973
- Source status: dirty
- Full source-tree identity: sha256:bd594bb2de3927c7c87aa2668eb94a53d8332e58e88b671baa2ebdd60ca74637
- Dependency-lock identity: sha256:799b0222c9df8e14757ddacd8bf59da44adca8bf8d0c5402d3fda36970603be1
- Evidence schema: gridlab-run-evidence/v4
- Portable reuse: false

The results are therefore excluded from Compare for two independent reasons:
unavailable paired-cycle evidence and dirty-source provenance.

## Root cause and production reproductions

The strategy attaches the planned paired rung price to its order intent in
gridlab/src/gridlab/strategy/grid.py:429. With exchange rules enabled, order
placement passes the accepted order price through ExchangeQuantizer in
gridlab/src/gridlab/engine/engine.py:315-325; the quantizer is implemented in
gridlab/src/gridlab/execution/exchange_rules.py:49-80. The projection adapter
then compares the exact accepted order price to the virtual paired obligation
price in gridlab/src/gridlab/engine/projection_accounting.py:123-125.

That exact comparison is intentional. The canonical obligation and the
venue-accepted order need one shared venue-valid rung representation. A
tolerance comparison, silent replacement, or weakening of identity checks
would hide a contract difference. The exact Search trial replays used the
stored candidate requests and the same month, dataset, and range through
compute_gridlab_run_evidence(); only the paired-price field mismatched.
Rung, quantity, and epoch identities matched. Only these two bounded Search
trials were replayed, taking about 30.5 seconds total. No holdout interval was
read.

For both Search results, run-level provenance.computed is true while
paired_cycles is listed in unverified_sections; the section has
available = false, status = unavailable,
reason = accepted_paired_order_contract_mismatch, and
completed_cycle_count = null. This is not a computed zero.

Ticket 17's candidate-bound producer artifacts are separate executions, not
the Search result sections:

| Candidate | Producer job | Artifact identity | Candidate artifact configuration | Execution configuration | Development dataset |
| --- | --- | --- | --- | --- | --- |
| 0 | cadb1db4-fc69-46c7-ae02-2cf42e01f4b9 | sha256:sha256:05d6c8cb5d3500241dec597dccb2359dbf630e0dc3be78594149de6b7290e377 | configuration/v1:sha256:1d2caa37053b7168e923855bfaad6bb14556e70968ee629338af4a412121e796 | execution-configuration/v1:sha256:7b27093b07e776d8ca9ba75306dd832fc3a661e45e7a7c600a0a5db9e3481fee | sha256:19a243a864b48c53bd1abee8b18cfb14fe329ca9f71c0ddc13904ed1b8b8ebe4 |
| 1 | 92167c39-390d-4054-aa5b-a3f6a72cf2be | sha256:sha256:799ff5366039d5f1d7751eee816b21c2e6b1317122316b96eb6ba2e3a2a30449 | configuration/v1:sha256:fcc2d66a5a4d5027f11d5c128ccc2c91769795c7c528ab346e63fb96fe99df3b | execution-configuration/v1:sha256:07e379d6efd331a05277c48b4d6e3efc35ae7b73bd0a4c0d907d924f600cac51 | sha256:19a243a864b48c53bd1abee8b18cfb14fe329ca9f71c0ddc13904ed1b8b8ebe4 |

Both Ticket 17 artifacts report all eight required sections computed and no
unverified sections. Their canonical primary cycle evidence is
canonical-allocation-projection/v1, computed with count zero and realized
cycle result zero matching the trade ledger. That is a computed zero for those
separate executions; it does not establish that their historical zero remains
valid after Ticket 112 corrects venue-price binding. Candidate 0's primary
BTCEUR primary artifact identity is
sha256:3026e38b2ea673978197c168e57eb4c3ed8152d6bac47359dd1b3999c48bbc22.
Its dataset identity is
sha256:76431c6594d0d8c72c772b3e4ecf20349b13be00600fd67611a5a6792d155958,
range identity
sha256:0b24fcfb961290666eeb4b49c840447aa80e4e2d05a32d11b67d13b7ad35de2e,
and calendar identity
sha256:dbabe81a68c71bfe851a29c70fd91ba3da00a33b893519880faa3bf65729144fe.
The shared producer identity is
gridlab/ticket-59/development-only-panel-robustness-job/v4.

The minimal engine reproduction uses the three candles and exact configuration
in the persisted Python diagnostic. With exchange rules disabled, it returns
available paired-cycle evidence, one completed cycle, and
Decimal('5.034999999999994') realized quote result. With rules enabled and
tick size 1.0, it reports unavailable evidence with
accepted_paired_order_contract_mismatch and a null cycle count. This diagnostic
is a reproduction of current behavior, not a replacement for Ticket 112's
regression tests.

## Affected-scope matrix

| Surface | Finding | Required handling |
| --- | --- | --- |
| Search Compare | Both results have unavailable paired cycles and dirty-source provenance. | Exclude both until new committed-source executions satisfy both contracts. |
| Ticket 17 candidate artifacts | Artifacts are computed under the prior price-binding semantics; their zero cycles are separate from Search's unavailable cycle evidence. | Assess staleness and requalification after Ticket 112; do not assume computed zero remains valid. |
| Ticket 58 explorer | Partial and complete fills are canonical events; paired-cycle evidence may be unavailable. | Show actual fill rows and backend availability/reason, distinguishing computed zero from unavailable. Do not infer a cycle in the browser. |
| Ticket 60 candidate handoff | Independent walk-forward claims cannot rely on the current frozen, later-selected candidate across historical folds. | Keep this evidence out of independent-selection eligibility until Ticket 113 defines and verifies the method. |
| Ticket 77 compiled parity | The existing exact-parity test does not exercise this venue-enabled mismatch. | Ticket 112 must add reference/compiled parity with exchange rules enabled. |
| Historical Tickets 16–20 and 49–51 | The full five-year interval was already used; Ticket 101 owns historical requalification requirements. | Preserve old artifacts, record exposure, and require appropriately requalified evidence. |

## Walk-forward selection exposure

Ticket 101 establishes 48 months of development,
[2021-07-01, 2025-07-01), with 24-month training windows and eight
three-month test folds, plus a separate nominal 12-month locked holdout,
[2025-07-01, 2026-07-01).

gridlab-studio/backend/research_candidate_binding.py:131-180 binds the exact
Search candidate into a BacktestRequest; it does not pass a panel_space.
gridlab/src/gridlab/research/panel_robustness.py:1012-1021 uses
base.get("panel_space") or {}. The empty ParamSpace contains one empty
combination, so the candidate-bound producer evaluates the same frozen Search
configuration in every fold. It does not perform meaningful fold-local
parameter selection.

The Search interval [2025-06-01, 2025-07-01) directly overlaps fold 8's test
interval [2025-04-01, 2025-07-01). The later Search selection was also
retrospectively applied to each earlier fold. Thus all folds are selection
exposed for a claim that the candidate was independently selected inside each
fold, even though only fold 8 has direct calendar overlap with the Search data.
This is a methodology and evidence-classification issue, not a Ticket 59
accounting regression.

## Partial-fill limitation and historical holdout

Ticket 08 owns canonical cumulative partial-fill domain accounting. The
Ticket 48 projection bridge currently marks a partial inventory-changing grid
fill unavailable as partial_grid_fills_are_not_supported at
gridlab/src/gridlab/engine/projection_accounting.py:262-264; the behavior is
locked by gridlab/tests/test_engine_projection_accounting.py:444-469. Ticket
48 owns that downstream evidence bridge, but its resolved issue has no open
follow-up for supporting partial-fill cycles. Ticket 58 already requires
rendering partial fills and missing evidence honestly. Ticket 112 must not
absorb a broad partial-fill accounting redesign. No separate partial-fill
ticket is created by this approval.

Tickets 49–51 consumed the complete [2021-07-01, 2026-07-01) interval. The
nominal final twelve months were therefore historically exposed and cannot be
treated as an unseen promotion holdout. Ticket 101 isolates new development
evidence from the locked holdout and records that historical Ticket 16/17/18
artifacts and dependent Ticket 20 decisions require requalification. It does
not maintain a durable cross-artifact exposure ledger or stop a later freeze
from naming previously exposed data as unseen. Ticket 103 atomically consumes
one holdout per candidate family, but its single-use boundary does not
reconcile earlier artifacts or exposures across unrelated families and freezes.
Together, Tickets 101 and 103 do not enforce historical holdout novelty; a
metadata-based correction remains necessary. No holdout values were queried or
read during this investigation.

**Ticket 114 — proposal, ready for human review:** Prevent historically exposed
ranges from qualifying as unseen holdouts. It proposes an immutable,
metadata-only exposure check using source lineage and exact ranges, failing
closed for overlap or unknown history, and extending Ticket 103's existing
durable boundary where appropriate. It does not choose a replacement interval,
run a qualification, or authorize implementation. It is separate from the
approved paired-cycle and walk-forward tickets.

## Global ticket allocation and dependency graph

The cross-repository inventory found Azure Tickets 108–111 occupied, with
Azure Ticket 108 still claimed for the isolated ENGINEERING_PAPER runtime.
Inspection of active branch tips, issue maps/files, and linked worktrees found
112–114 available before this correction. Backtester paired-cycle and
walk-forward work is now numbered 112 and 113; 114 is reserved for the
separate historical-exposure proposal. The initial docs commit
`6ace119738b70d6ee7fa1b439db1d89e7a9d9fb0` recorded the Backtester issues as
108/109; that historical revision is superseded by this renumbered state. No
Azure ticket, worktree, implementation, or ownership was changed.

The exact dependency graph is:

- Ticket 112 has no implementation blocker and blocks Ticket 58's paired-cycle
  evidence acceptance.
- Ticket 113 has no implementation blocker and blocks Ticket 60's use of
  independently selected walk-forward evidence. Ticket 60 also remains blocked
  by Tickets 58 and 59; Ticket 112 reaches it transitively through Ticket 58.
- Ticket 114 is `ready-for-human`, depends on already-resolved Tickets 101 and
  103, has no current `Blocks` edge, and remains independent of Tickets 112 and
  113 until approved.

## Independent reviews and verification limits

| Review or check | Finding |
| --- | --- |
| Independent Standards review | Found no Ticket 59 implementation regression. The comparison correctly fails closed; the missing paired-cycle section is upstream of the UI. The existing test coverage did not demonstrate the venue-enabled Search defect. |
| Independent Spec review | Confirmed the upstream evidence boundary and scope split. Its initial interpretation that the generic per-fold search call implied fold-local selection was narrowed after tracing the candidate-bound request: its parameter space is empty and the selected candidate is frozen. |
| Ticket 77 parity attempts | The focused command gridlab/tests/test_ticket77_compiled_kernel.py::test_grid_accounting_and_fee_asset_outputs_have_full_parity -q was attempted twice, once with default environment and once with NUMBA_NUM_THREADS=1 and NUMBA_THREADING_LAYER=workqueue. Both emitted the test dot and 100% marker, then stalled during process teardown and were interrupted with nonzero exit. These attempts are not counted as passing. |
| Durable three-candle diagnostic | The script exited 0 and produced the expected enabled/disabled outcomes above. It is an independent reproduction, not yet a production regression test. |
| Documentation profile | tools/verify.py --profile docs selected the docs profile, then exited 1 in the repository-wide static quality baseline after 30.5 seconds. It reported formatting, lint, and typing findings in unrelated backend, engine, runtime, test, and tool source files; none of the changed documentation paths were listed. The 30-second advisory budget was exceeded by 0.5 seconds. |
| Initial focused document checks | The original documentation commit checked seven changed/new files, required titles, local map links, ticket-number availability, and trailing whitespace. Those checks passed for the then-current 108/109 numbering. |
| Renumbering follow-up checks | Passed: corrected issue titles/filenames, all local issue-map links, dependencies, proposal status, report and diagnostic references, and the global-numbering convention were checked. The changed set is documentation plus the preserved diagnostic's ticket-reference comment; no production source or unrelated user file changed. |
| Production-source verification | No corrected-source production Search was run. The existing Search source was dirty and no implementation commit exists in this investigation. Ticket 112 requires a new bounded Search after a clean implementation commit. |
| Historical holdout | Only calendar metadata and issue records were inspected. No locked-holdout data or values were accessed. |

The exact two stored Search trial requests were replayed for diagnosis; the
ad-hoc replay instrumentation was not saved as a separate script. The durable
three-candle diagnostic is preserved, and Ticket 112 must convert the case to
engine regression coverage. No interrupted Ticket 77 test is represented as a
pass.

## Approved work and dependency state

- **Ticket 112 — Align canonical paired-cycle obligations with venue-accepted
  rung prices:** created and ready for implementation. It blocks Ticket 58
  acceptance. It preserves exact equality and canonical identity.
- **Ticket 113 — Preserve walk-forward parameter-selection and evaluation
  integrity:** created and ready for implementation. It blocks the Ticket 60
  workflow that relies on independently selected walk-forward evidence.
- **Ticket 114:** separate `ready-for-human` proposal to prevent historical
  exposures from being represented as unseen. It depends on resolved Tickets
  101 and 103, has no current blocking edge, and is not approved for
  implementation.
- **Ticket 59:** remains resolved and integrated at
  d5579ee8055b72ae05519ff1f11b59563d018315.
- **Ticket 58:** existing visualization work can proceed after its existing
  blocker; paired-cycle evidence acceptance remains gated by Ticket 112.
- **Ticket 60:** remains blocked by Tickets 58, 59, and 113 for the
  independent-evidence workflow. Ticket 112 is inherited through Ticket 58
  acceptance.
- **Ticket 107:** not started or changed.

Implementation order: complete Ticket 112 before accepting Ticket 58's
paired-cycle evidence; resolve Ticket 113 before Ticket 60 uses evidence as
independently selected walk-forward evidence. Tickets 112 and 113 can be
implemented independently. Ticket 114 remains a separate proposal pending
human approval and must not be started with this corrective work.
