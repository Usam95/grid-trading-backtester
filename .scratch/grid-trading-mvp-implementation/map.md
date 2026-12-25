# Grid trading MVP implementation map

## Concurrent Azure Engineering Paper and Testnet collection

Tickets 179–185 are reserved across this map and the Azure worktree map.
Ticket 186 was allocated after inspecting both repositories' issue maps and
files, all 193 local and remote refs, and 121 linked worktrees. The highest
active or reserved number was 185. Ticket 187 was allocated after checking
both repositories' maps and issue files, local and remote refs, and linked
worktrees; the highest previously occupied number was 186. Previously
withdrawn provisional numbers remain historical.
Ticket 188 was allocated after checking both repositories' maps and issue
files, local and remote refs, and linked worktrees; the highest previous
occupied or reserved number was 187.
Ticket 189 was allocated after checking both repositories' maps, issue files,
local and remote refs, and linked worktrees; no higher active or reserved
number was found. Ticket 190 was allocated after checking both repositories'
maps, issue files, local and remote refs, linked worktrees, and active map or
handoff reservations. The highest active number was 189; references to 203–209
in an older branch map are explicitly superseded and inactive. Ticket 191 was
allocated after checking both repositories' maps and issue files across all
local and remote branch tips, plus linked worktrees; no higher active or
reserved number was found.
Ticket 192 was allocated after checking both repositories' maps, issue files,
active refs and linked worktrees; no higher active or reserved number was found.
Ticket 192 is claimed on its dedicated feature branch. Ticket 193 was allocated
after checking both repositories' issue maps and files, active refs and linked
worktrees; no higher active or reserved number was found.
Ticket 194 was allocated after checking both repositories' maps, issue files,
active refs and linked worktrees; no higher active or reserved number was found.
Ticket 195 was allocated after checking both repositories' issue maps and
files, all local and remote refs, and linked worktrees; 194 was the highest
active or reserved number found. Ticket 196 was allocated after checking both
repositories' issue maps and files across all refs and 133 linked worktrees,
including map and handoff reservations; 195 was the highest active or reserved
number found. Ticket 197 was allocated after a targeted inventory of both
repositories' maps, issue files, local and remote refs, and linked worktrees;
no Ticket 197 reservation or ref existed, and 196 was the highest occupied
number.

**Goal.** Run independent Engineering Paper and Spot Testnet services with
one active grid per symbol, progressing to five paired symbols. Collect and
download verified market and execution evidence for later local replay.
Simulator replay and comparison UI are deferred. Collection starts at warmup.

| Ticket | Direct blockers | Initial state |
| --- | --- | --- |
| [179 — Define paired experiments and the replay input contract](issues/179-define-paired-experiment-and-capture-contract.md) | None | Resolved |
| [180 — Record replay inputs for Paper and Testnet](issues/180-record-replay-inputs-for-paper-and-testnet.md) | 179 | Open, blocked |
| [181 — Run multi-symbol Engineering Paper with shared allocation](issues/181-run-multi-symbol-engineering-paper.md) | 108, 179 | Open, unblocked |
| [182 — Export verified replay bundles for local use](issues/182-export-and-verify-replay-bundles.md) | 29, 180 | Open, blocked |
| [183 — Rehearse concurrent Paper and Testnet campaigns on Linux](issues/183-rehearse-concurrent-linux-campaigns.md) | 110, 164, 181, 182 | Open, blocked |
| [184 — Validate concurrent multi-symbol operation on Azure](issues/184-validate-concurrent-azure-pilot.md) | 33 pilot, 34 pilot, 111 G, 183 | Open, blocked |
| [185 — Collect and deliver paired Azure evidence](issues/185-collect-and-deliver-paired-azure-evidence.md) | 184 | Open, blocked |
| [186 — Keep stale Paper market data from crashing the campaign](issues/186-keep-stale-paper-market-data-from-crashing-campaign.md) | None | Resolved |
| [187 — Align Paper cross-stream skew with freshness window](issues/187-align-paper-cross-stream-skew-with-freshness-window.md) | None | Resolved |
| [188 — Widen Paper depth receive freshness](issues/188-widen-paper-depth-receive-freshness.md) | None | Resolved |
| [189 — Bound Paper market processing slices](issues/189-bound-paper-market-processing-slices.md) | None | Resolved |
| [190 — Keep Paper capture through freshness freezes](issues/190-continue-paper-capture-after-freshness-freeze.md) | 186, 189 | Resolved |
| [191 — Serialize Paper coverage with operating boundaries](issues/191-serialize-paper-coverage-with-operating-boundaries.md) | None | Resolved |
| [192 — Recheck delayed Paper WebSocket trades against REST](issues/192-recheck-delayed-paper-websocket-trades.md) | None | Claimed |
| [193 — Guard Paper coverage updates against concurrent freezes](issues/193-guard-paper-coverage-updates-against-freezes.md) | None | Resolved |
| [194 — Align Paper coverage with the durable operating clock](issues/194-align-paper-coverage-with-operating-clock.md) | 193 | Claimed |
| [195 — Align Paper trade freshness with the five-second window](issues/195-align-paper-trade-freshness-with-five-second-window.md) | None | Resolved |
| [196 — Resnapshot Paper depth after coverage exhaustion](issues/196-resnapshot-paper-depth-after-coverage-exhaustion.md) | None | Resolved |
| [197 — Serialize Paper deadline freezes with runtime writes](issues/197-serialize-paper-deadline-freezes-with-runtime-writes.md) | None | Resolved |

### Implementation order

1. Tickets 108 and 179 are resolved. Continue 164 and close 29's retention gap in parallel.
2. Build 180 after 179, then 182 after 29 and 180. In parallel build 181 after 108 and 179, then package the Paper service and secure CLI in 110.
3. After 110, 164, 181 and 182, prove both CLI control paths, release integrity, recovery and combined capacity locally in 183. Missing CLI proof blocks this step. Studio work in 109 can proceed independently after its own prerequisites.
4. Use 183 measurements and 174 design inputs for the combined 111 G preview. Record separate approval under 111 H before any cloud mutation. Execute the pilot sections of [33](issues/33-provision-secure-minimal-azure-node.md) and [34](issues/34-connect-azure-evidence-secrets-monitoring.md) in order.
5. Tickets 186–194 keep stale Paper inputs fail-closed, match processing slices and freshness gates to observed stream timing, preserve capture through a freeze, recheck delayed cross-source trades without rewinding the REST cursor, serialize coverage updates with durable-boundary reads and concurrent SQLite freeze commits, and align coverage with the durable operating clock. Validate both runtimes and downloaded evidence on Azure in 184 only after the local Linux prerequisites are met; proceed to 185 only at the accepted concurrency and within approved campaign windows.
6. Ticket 196 owns the bounded Paper depth snapshot recovery, its capture/identity and REST-budget contract, and focused regressions. Reattempt the local one-hour Paper test only after recovery passes; start the three-hour run only after a healthy one-hour pass.
7. Ticket 197 reproduced and fixed timer-driven Paper freeze overlap with runner-owned writes. Its one-hour run retry is pending; preserve the five-second freshness policy and existing SQLite timeout.

**Scope of acceptance.** A pilot milestone requires an evidence-backed entry for the exact release and host in its owning ticket. The pilot uses 110 and 183 for bounded release checks. Full qualification still follows 31 → 32 → formal 33 → formal 34 → 35 → 36 with each ticket's other prerequisites. Pilot completion leaves those formal decisions open.

The canonical 109–111 files live in the sibling backtester-azure-infra
worktree. Ticket 108's current runtime evidence lives in this checkout.
Cross-worktree dependencies use the globally assigned ticket numbers.

## Global ticket allocation

- [178 — Share quote-only grid variants across historical and Testnet decisions](178-quote-grid.md) — resolved (offline)

Ticket numbers are globally unique across the Backtester and
backtester-azure-infra repositories. Azure occupies Tickets 108–111 and 117; this
Backtester follow-up uses 112–114, 116, and 118. Ticket 115 is occupied by the active
`codex/ticket-115-side-specific-activation` branch. Future allocations must follow
`docs/agents/issue-tracker.md` and inspect both repositories' maps, issue files,
active branches, and worktrees before reserving a number.

## Decisions so far

- Ticket 191 — the local Paper campaign exposed a coverage-clock regression when market processing advanced the per-grid coverage clock concurrently with the durable-boundary watcher applying an earlier freeze timestamp. Coverage updates now share the boundary lock, and a processed observation polls durable boundaries first. The focused earlier-boundary regression and all 29 runner tests pass; Ruff and diff checks pass. The one-hour and three-hour local duration runs remain pending. See [Ticket 191](issues/191-serialize-paper-coverage-with-operating-boundaries.md).

- Ticket 192 — the local Paper campaign exposed delayed Binance WebSocket aggregate trades arriving after REST had advanced the cursor and evicted their cross-source record. An exact-ID REST recheck preserves the committed cursor and still rejects missing or conflicting evidence. Its focused connector tests pass. The first local shakedown after this change stopped on the separate Ticket 193 boundary race before a duration result; see [Ticket 192](issues/192-recheck-delayed-paper-websocket-trades.md).

- Ticket 193 — the first local shakedown after Ticket 191 exposed a second coverage-clock race: an external durable freeze could commit after the runner polled boundaries but before it advanced coverage. A short SQLite write-intent guard now serializes that read-and-update pair with external freeze commits. Exact-totals concurrency regression, the runner module (30 tests), isolated-runtime module (29 tests), Ruff, and diff checks pass. See [Ticket 193](issues/193-guard-paper-coverage-updates-against-freezes.md).

- Ticket 194 — the merged Ticket 192/193 local build failed after 84,340 ms of active coverage because Paper coverage used Binance-calibrated time while durable freeze boundaries used host UTC. Coverage now projects the boundary monotonic instant into the runner clock domain and leaves the durable UTC timestamp unchanged. A deterministic 30-second-offset regression fails before the fix and passes after it; the full Ticket 108 runner and Ticket 21 isolated-runtime modules, Ruff, and diff checks pass. Local Paper shakedown remains pending. See [Ticket 194](issues/194-align-paper-coverage-with-operating-clock.md).

- Ticket 195 — pilot23 safely froze when the latest reconciled trade reached 4.843 s age and trade/depth event skew reached 4.363 s, despite depth event and receipt ages of 0.480/0.222 s. Engineering Paper now aligns its latest-trade and cross-stream limits to the existing five-second depth/valuation window, and still rejects evidence older than five seconds. Focused policy, reconciler, and strategy-freshness regressions pass. The one-hour and three-hour local runs remain pending; Testnet, live policy, and Azure are unchanged. See [Ticket 195](issues/195-align-paper-trade-freshness-with-five-second-window.md).

- Ticket 196 — Pilot 29's depth coverage exhaustion now has a bounded same-generation REST resnapshot path. Paper allows three refreshes, holds BBO output until a sequence-valid bridge, captures refresh diagnostics, accounts request weight/response bytes/elapsed time in preflight, and preserves fail-closed interlocks. WSL validation caught and fixed checkpoint budget round-trip plus whole-service startup failure on an incompatible interrupted run; blocked runs now stay untouched while other authorized IDs remain available. Checkpoint, restart, Paper service, CLI, release, unit, connector, preflight, and capture checks pass. Pilot 31 is incomplete with partial evidence retained; a fresh one-hour run then a three-hour follow-up remain pending. See [Ticket 196](issues/196-resnapshot-paper-depth-after-coverage-exhaustion.md).

- Ticket 197 — Pilot 33's exact SQLite lock owner was not retained, but a deterministic regression reproduced the same `BEGIN IMMEDIATE` admission failure when the one-hour timer froze concurrently. The runner now serializes Paper generation binding, market admission/processing/dispatch, safety evidence, and closed-kline writes with its existing boundary lock; expired waiting batches are skipped. The five-second freshness rule and SQLite timeout are unchanged. The Ticket 108 runner module (33 tests), Ticket 21 isolated-runtime module (31 tests), Ruff, and diff checks pass. Pilot 33 remains failed; a fresh one-hour run is still pending. See [Ticket 197](issues/197-serialize-paper-deadline-freezes-with-runtime-writes.md).

- Ticket 187 — the Azure captures showed a 1.526 s trade/depth event skew and a depth event age of 4.003 s with 3.861 s receipt age. Paper now allows 4 s cross-stream skew, 5 s depth event age, and keeps the 4 s receipt-age bound. Ticket 186's stale refusal remains fail-closed. Focused regression covers accepted/rejected boundaries; Azure duration validation remains pending. See [Ticket 187](issues/187-align-paper-cross-stream-skew-with-freshness-window.md).
- Ticket 188 — pilot18 exposed a second edge: the depth receipt was 4.00178 s old at canonical safety evaluation, 1.78 ms above the four-second receive cap. The run sealed after 514,804 ms of active coverage without reaching its one-hour deadline. Paper now allows depth event and receive ages up to five seconds, retaining fail-closed behavior beyond that. The focused freshness module passed (8 tests), and the affected launch-policy assertions passed (2 tests); Azure revalidation remains pending. See [Ticket 188](issues/188-widen-paper-depth-receive-freshness.md).
- Ticket 189 — pilots19/20 remained incomplete after Paper processing batches reached 4.13 s receive-to-commit latency and a depth observation aged to 4.83 s against the five-second safety boundary. Paper admission/processing slices are now capped at 48 observations; the five-second fail-closed freshness policy is unchanged. The 37 focused runner, freshness, and canonical-batch tests pass. Azure duration validation remains pending. See [Ticket 189](issues/189-bound-paper-market-processing-slices.md).

- 2026-12-23 — [Ticket 108](issues/108-implement-isolated-engineering-paper-runtime.md) resolved by owner direction with the 30-minute endurance check waived for closure. Ticket 181 is unblocked. The [six-hour Testnet baseline](../../analysis-reports/testnet/five-symbol-six-hour-results-2026-12-23.md) reconciled at deadline with zero fills and missed readiness thresholds. Ticket 164 remains claimed.

- [Ticket 179](issues/179-define-paired-experiment-and-capture-contract.md) resolved the versioned manifest and replay-input contract, with live public connector and archived journal verification. Ticket 180 can use the contract for paired collection.

- Ticket 58 follow-up (2026-12-12) — [test6 execution review](../../analysis-reports/test6-grid-review/README.md). Bootstrap event parity and planned grid prices restored for new runs. Original artifacts stay immutable. Two fills, one closed trade and zero paired cycles were reproduced.

- Ticket 150 — resolved on `codex/ticket-150-research-studio-accessibility`. Research Studio now has one main landmark, a keyboard skip link, stable modal focus and keyboard containment, accessible chart controls/data, and audit deep-link focus after delayed evidence. Focused Vitest, typecheck/build, and three browser checks passed; the unit tests used a temporary uncommitted Testing Library resolver. No Search job was submitted. See [Ticket 150](issues/150-research-studio-accessibility.md).

- Ticket 139 — resolved on `codex/ticket-139-results-catalogue-token`. Results cache identity now uses project-scoped lifecycle and benchmark content while ignoring heartbeat-only writes. Focused Ticket 57/68 checks passed; no Search job was submitted. See [Ticket 139](issues/139-results-catalogue-token.md).

- Ticket 129 — resolved on `codex/ticket-129-bind-real-panel-evidence-to-candidate-decisions`: preserve the separate strict-minute and resampled-daily evidence identities and bind them through a verified per-symbol source/calendar contract. The reduced real-producer route test passed without erroneous identity rejection; synthetic policy economics do not imply profitability. See [Ticket 129](issues/129-bind-real-panel-evidence-to-candidate-decisions.md) and [ADR 002](../../docs/adr/002-bind-distinct-development-evidence.md).

- Ticket 133 — resolved: Ticket 17 candidate gates now consume independently executed rolling primary test-fold evidence with unique classified-day coverage; whole-development replay remains diagnostic. See [Ticket 133](issues/133-bind-ticket17-gates-to-rolling-test-evidence.md). This unblocks Ticket 134; Ticket 135 remains a separate policy decision.

- [Ticket 61](issues/61-migration-parity-retirement.md) is resolved under the
  user's explicit direction to retire Classic Research, skip capacity testing,
  and merge with fresh Search blocked. The source-bound capacity report is stale;
  no current 512-trial qualification or complete-gate pass is claimed.
  A follow-up also removed the opt-in vanilla Studio and historical read-only
  job lookup routes; existing V1 bookmarks no longer resolve in V2. The three
  ignored archival repositories were removed from the sibling checkout too;
  dated audit reports retain historical citations.

- Ticket 118 — resolved on `codex/ticket-118-research-calendar-v2`: version the
  research method for the verified 44-month nine-symbol source interval, with
  34 development months (22 training plus four 3-month folds) and a reserved
  10-month historical holdout. The five-symbol Ticket 17 panel remains fixed;
  Ticket 114 exposure still prevents an unseen-holdout claim. No production
  research or holdout run is part of this ticket. See
  [Ticket 118](issues/118-version-research-calendar-for-verified-44-month-source.md).

- Ticket 58 — resolved and locally integrated at `13f859b` on
  `codex/regime-aware-research-studio-migration` on 2026-12-03. Canonical
  fills, native base-asset buy fees, exact evidence, paired-cycle availability,
  and full-history V2 drill-down passed focused validation. Ticket 60's software
  workflow is now resolved; Ticket 61 is the next Research Studio ticket.
  See [Ticket 58](issues/58-grid-trade-evidence-explorer.md).

- Ticket 100 — resolved on `codex/ticket-100-causal-research-execution`, based
  on the integration head containing Ticket 99. Conservative on-start resting
  orders now wait until a later candle, and latency/combined transforms preserve
  valid OHLC with content-bound transform identities. Focused engine, fill,
  Ticket 16/17/18/20, Ticket 19, Ticket 77 parity, and no-lookahead checks passed.
  Controlled evidence changed from a bar-0 fill/equity 1005/holdings 1.0 to no
  fill/equity 1000/holdings 0; historical Ticket 17 economics are invalidated
  and require a later full-scale rerun. Commit `ea4925e` is contained in required
  integration base `9a20ab3` on `codex/regime-aware-research-studio-migration`.
  Ticket 101's prerequisite was verified against that base. See
  [Ticket 100](issues/100-preserve-causal-canonical-research-execution.md).

- Ticket 101 — resolved on `codex/ticket-101-development-holdout-isolation`.
  The shared fold-geometry contract derives 48 development months
  `[2021-07-01, 2025-07-01)` and a separate 12-month holdout
  `[2025-07-01, 2026-07-01)` from the 60-month source window. Ticket 16–18
  engine inputs stop before the holdout; source, development, and locked-holdout
  identities are distinct and deterministic. Holdout-only shocks leave Ticket
  17 development sections and Ticket 18 metrics unchanged; missing development
  fails closed while missing holdout is reported separately. Focused Ticket
  16/17/18, route, boundary, identity, and derived-interval regressions passed.
  Historical Ticket 16/17/18 artifacts and Ticket 20 decisions relying on them
  require requalification; prior artifacts remain intact. Implementation commit
  `c2615129cb6e9923aed0a7c80d35fe1f2dd79436` and resolution commit
  `9a94d896804eb910da9e247df6997bfdcf261aad` were fast-forwarded into the
  integration base on 2026-11-30. Ticket 102 is now unblocked. See
  [Ticket 101](issues/101-isolate-development-evidence-from-holdout.md).

- Ticket 102 — resolved on `codex/ticket-102-candidate-evidence-binding`.
  Tickets 16–18 now share a normalized execution-configuration identity bound to
  the exact development dataset; Ticket 17's producer-owned 17-gate manifest and
  all panel development dataset identities are enforced before ranking. Missing,
  stale, mismatched, incomplete, and explicitly fixture-backed evidence fails
  closed. Focused Ticket 16/17/18, identity/provenance/accounting, API, and
  fixture-backed reduced-scale route tests pass. The reduced route used a
  two-month window and one fold; zero positive paired-cycle value means it does
  not qualify candidate economics. No full-scale candidate-specific production
  evidence was produced, so current posture remains `NO_ELIGIBLE_CANDIDATE`.
  Implementation commit `2c62054be443a45dd8ffc58b70cc66b9fd252c22` and
  resolution commit `38e899e0afae46b8c867c623a99558f6537cb57a` were fast-forwarded
  into the integration branch on 2026-11-30; no merge commit was created. See
  [Ticket 102](issues/102-bind-candidate-gates-to-execution-identity.md).

- Ticket 103 — resolved on `codex/ticket-103-atomic-holdout`
  (`142b02c13f04ee3a27674ffa2b8120187c060e15`): the existing SQLite store
  claims the family, exact verified Ticket 16/18 finalist handoff, holdout range,
  freeze, and bundle intent before either runner starts. A controlled two-
  connection interleaving rejects the runner-up before its callbacks; atomic
  minute/event sealing, explicit restart recovery, same-state package byte
  identity, transition allowlists, and independent admission hashes are covered.
  Legacy records remain readable but cannot authorize new evaluations. The
  current Studio API has no holdout-evaluation/package route; its unverified
  candidate-selection response cannot create a freeze. Focused Ticket 103/20
  engine and Ticket 18 API regressions passed (44); no real locked holdout was
  evaluated. Implementation commit 142b02c13f04ee3a27674ffa2b8120187c060e15
  is an ancestor of integration head 8e488b65ae40e3fa0958f048e62997edac004ff2;
  the named feature branch ref was not merged. See
  [Ticket 103](issues/103-enforce-atomic-holdout-consumption-and-admission.md).

- Ticket 112 — implementation and focused regressions are complete on
  `codex/ticket-112-venue-quantized-paired-cycle-binding`. Clean-source
  production Search computed level-10 cycle evidence and level-12 computed
  zero; the exact backend comparison grouped those results and explicitly
  excluded level 8 for unavailable paired-cycle evidence. Per operator
  acceptance, the backend comparison satisfies Ticket 112; production-browser
  side-by-side presentation is not required. The possible locked-holdout summary
  exposure was transferred to Ticket 114 and is not a Ticket 112 blocker because
  its source diff changed no audit or holdout-isolation behavior. Ticket 112 is
  resolved and integrated at `095d9c8f7108b1c950557599f0376d97901f5e64`.
  Ticket 58 is unblocked from Ticket 112 and retains its separate unavailable
  evidence responsibilities. See the
  [Ticket 112 Answer](issues/112-align-canonical-paired-cycle-obligations-with-venue-accepted-rung-prices.md).
  Investigation and the deterministic reproduction remain in the
  [Ticket 59 follow-up report](../../analysis-reports/ticket-59-follow-up-paired-cycle-provenance.md)
  and [reproducible diagnostic](../../analysis-reports/ticket-59-paired-cycle-price-binding-repro.py).

- Ticket 113 — resolved and locally integrated at merge
  `201fb11d2729a26b452fc655fafcdece5e8abea6`. Implementation commits
  `2a65cf7b9ef24f2934630c123a6625436862fd2b` and `1a0caf7` are preserved.
  Ticket 60 may consume the new backend methodology evidence after Ticket 58.

- Ticket 114 — proposal, ready for human review: prevent previously exposed
  historical ranges from qualifying as unseen promotion holdouts. Tickets 101
  and 103 cover development isolation/requalification and atomic single-family
  consumption, respectively, but do not enforce a cross-artifact historical
  exposure check. No holdout values were accessed; no replacement interval is
  selected. This proposal is separate from Tickets 112 and 113 and is not
  approved for implementation.

- Ticket 116 — resolved: inventory and verify production archive manifests and
  partition checksums, report descriptive and strict-replay readiness, and
  provide stale-plan-checked per-symbol repair dispatch through the existing
  durable sync path. All ten symbols were refreshed through 2026-12-03 UTC;
  the dated inventory records zero pending partitions, a common verified
  ten-symbol range from 2024-05-23 to 2026-12-03, and 89 older official
  source-quality findings kept outside strict replay. Historical research
  remains unchanged.
  See [Ticket 116](issues/116-inventory-production-archive-readiness-before-research-restart.md).

- Ticket 104 — resolved on `codex/ticket-104-research-e2e-validation`, based on
  integration commit `c8ba39dfd985421bead655fae315dc2ff29f888a`; feature branch
  not merged. Implementation commit `1f8770df8b57886ef9b3cb39cb4b8dc15b9582fb`
  (`test(research): establish fast end-to-end pipeline validation`). Added
  isolated bounded `smoke`, `integration`, and `recovery`
  profiles, machine and human reports, stage dependency enforcement, identity
  and resource measurements, and cleanup-safe timeout reporting. Smoke completed
  in 7.742s, integration in 119.059s, and recovery in 162.766s (5/5 recovery
  groups passed). Search remains correctly blocked by stale capacity evidence;
  the Studio project flow lacks candidate-scoped holdout and package routes, and
  one-month validation data cannot establish production walk-forward/panel
  evidence. No real holdout was accessed. Evidence and full stage matrix are in
  [Ticket 104 readiness](../../analysis-reports/ticket-104-research-e2e-readiness.md)
  and its JSON companion. Ticket 105 was the next unblocked capacity
  requalification and has since been resolved below. The missing
  project-scoped routes remain blocked by Tickets 60 and 103. See
  [Ticket 104](issues/104-establish-fast-end-to-end-research-pipeline-validation.md).

- Ticket 105 — resolved on `codex/ticket-105-requalify-bounded-search-capacity`,
  based on `codex/regime-aware-research-studio-migration`; feature branch not
  merged. Capacity identity schema v5 covers 94 explicit Search executor and
  transitive-import files, including parent package initializers and resolvable
  package aliases; the closure regression checks each. Docs, frontend
  source/locks, tests, and reports do not invalidate Search source identity;
  whole-file changes within mixed scoped modules and development dependency
  changes in `uv.lock` do. Source revision `fb1f969`, capacity identity
  `sha256:1364bbb999f6a77001481dfb9823a8b85193c9c1592206e3531fd5a56e69cd28`,
  and unchanged workstation qualified `BOUNDED`; refresh took 13.402s with
  historical evidence reused. Clean-source durable Search smoke completed 1/1
  in 13.272s; integration completed 2/2 distinct configurations in 162.737s
  with two process workers. Both sealed artifacts were retrieved (ordinals 0
  and 1). Results remain `VALIDATION_ONLY`; no promotion authority or holdout
  access.
  The next blocker is the one-month walk-forward calendar, followed by the
  five-symbol panel and candidate/holdout/package route gaps. The 10,000-trial
  full canonical replay remains unqualified. See [Ticket 105](issues/105-requalify-bounded-search-capacity-for-current-identity.md)
  and the updated [Ticket 104 readiness report](../../analysis-reports/ticket-104-research-e2e-readiness.md).

- Ticket 83 — resolved (2026-09-06). Search identity mismatches now preserve one
  durable failed attempted trial with the expected/actual identity and stable
  error in both serial and process-parallel execution; parallel abort cleanup
  and cancellation races cannot leave restart-unsafe running trials. One
  backend-owned admissibility decision now drives ranking, finalist/selected
  Results projections, reuse, and Research V2 rendering. It fails closed for
  non-executed or failed trials, malformed/contradictory gate or provenance
  evidence, stale or corrupted artifacts, and contradictory persisted
  eligibility. Focused Ticket 83/66/80/57 backend regressions and the affected
  V2 component/typecheck verification passed, with the pre-existing malformed
  Ticket 66 legacy-cache fixture failure recorded in the ticket Answer.

- Ticket 79 — resolved (2026-09-03). The declared multi-year and staged search
  capacity qualification completed on the declared workstation and is
  **PARTIALLY_QUALIFIED**. Linear scaling, 93,000/525,600-bar warm replay,
  the 512-trial family, staged compact-outcome/finalist persistence, cache,
  retry/restart, and navigation evidence are proven. Heartbeat latency and
  representative job metadata missed budget, and full canonical replay of all
  10,000 staged trials remains unqualified. Evidence is recorded in
  `analysis-reports/research-capacity-qualification.json` and `.md`.

- Ticket 92 — resolved (2026-09-19). Capacity is **BOUNDED**: the backend admits
  only the declared selected-replay and total staged-canonical-replay envelopes,
  compact orchestration is not economic replay, and the full 10,000-trial
  canonical workload is explicitly rejected as **UNQUALIFIED**. Evidence and
  identity rules are sealed in `analysis-reports/research-capacity-qualification.json`
  and `.md`; this is not profitability evidence or trading authority.

- Ticket 96 — resolved (2026-11-29). Replaced the semaphore-backed Windows
  spawn-pool transport with per-worker duplex pipes, bounded sentinel-aware
  cleanup, explicit startup readiness, coordinator-loss exit, deterministic
  cancellation results, and focused failure-mode regressions. Post-reboot
  interpreter checks and repeated 64-trial runs at 2, 4, and 8 workers passed.
  Ticket 95 was subsequently resumed and resolved; see its decision below.

- Ticket 95 — resolved (2026-11-29). One 512-trial synthetic SOLEUR/90-day
  production-path baseline and one after-run measured a 34.808% wall-time
  reduction from throttling durable cancellation-status reads to 250 ms. All
  normalized evidence across seven artifact sections, per-trial execution
  identities, gates, ranking, and durable lifecycle outcomes matched. Aggregate
  peak RSS fell 9.685%; durable bytes rose 0.0027%. The 900-second target remains
  missed at 7.774x, full 10,000-trial canonical replay remains UNQUALIFIED, and
  no profitability or trading-authority claim follows. See
  `analysis-reports/ticket-95-bounded-search-profile.md`.

- Ticket 68 — resolved (2026-08-30). Long canonical replays now emit durable
  heartbeat/progress facts, retain honest trial counters, use range-scaled
  baseline estimates, and expose active/slow/stale/resumable/terminal states
  in Research Studio V2; focused backend, engine, frontend, typecheck, build,
  and Ruff verification passed.

- Ticket 69 — resolved (2026-08-31). Regime-aware transition decisions now
  consume bounded causal state in linear-time replay, while the original
  history-based evaluator remains as a pure differential reference. Fixed and
  randomized parity, warm-up/boundary, no-history-slice, timing, scaling, and
  representative economic replay checks passed; the 1,000→4,000 transition
  benchmark measured 4.31x after warm-up versus the recorded 11.3x baseline.

- Ticket 70 — resolved (2026-08-31). Completed-run results now compact
  repeated `BLOCK_EXPOSURE` posture records into exact bounded intervals with
  retained material gate/decision changes, preserve full grid plan and
  transition outcomes, include stable compaction/result schema identities, and
  render the four distinct evidence categories in Results. The long
  characterization payload reduced from 70,256,358 to 1,663 serialized bytes
  (100.0%); Ticket 69 plus Ticket 70 and focused backend/frontend verification
  passed. Ticket 71 and Ticket 72 were the next unblocked work; both are now
  resolved and Ticket 73 is the next unblocked work.

- Ticket 72 — resolved (2026-08-31). Research search lifecycle/lease/progress
  heartbeats now write a compact durable row beside the legacy detailed job;
  legacy rows backfill safely, status and startup discovery avoid detailed
  result bodies, and claim/cancel/seal/finalize races retain single ownership
  and terminal-state rules. A five-trial/1 MB-result heartbeat fixture showed
  identical 716-byte lifecycle updates for small and large payloads; the
  Ticket 72/64/68/56/57/Studio contract regressions and V2 status tests passed.
  Ticket 73/74 still own detailed-artifact migration/removal.

- Ticket 54A — resolved (2026-08-28). Added backend-owned activation rules and
  accessible conditional disclosure for range, spacing, and sizing controls.
  Guided hides inactive fields with an announced count; Advanced shows them
  disabled with reasons; backend identity/search activity normalizes the same
  dormant values. Ticket 55A is resolved; Ticket 56 is now resolved.

- Ticket 55A — resolved (2026-08-28). Removed the unrelated global XRPEUR
  historical import from active project benchmark catalogues while retaining
  it in the durable audit registry. Sealed actual allocation, holdings,
  bootstrap, fee/slippage, venue, calibration, and evaluation inputs into
  benchmark execution; buy-and-hold now reports acquisition cost evidence;
  comparison fails closed for missing/pending/incomplete/ineligible artifacts;
  and benchmark data/configuration/job access is project-scoped. Focused Ticket
  55A + 55 suites passed 18; canonical adaptive/range regressions passed 81;
  Research V2 typecheck, Vitest (42), build, Ruff, and contract regeneration
  passed. Ticket 56 is now resolved.

- Ticket 54 — resolved (2026-08-28). Research Studio V2 now configures the
  regime-aware strategy through one backend-validated 60-field catalogue,
  Guided/Advanced presentations, project/data-bound immutable identities,
  field-linked review, and responsive accessible controls. Final evidence: 25
  Ticket 53/54 backend tests, 38 V2 unit tests, typecheck/build, and 7
  real-backend browser tests passed. Ticket 55 is resolved; Ticket 56 is now resolved.

- Ticket 53 — resolved (2026-08-27). Research Studio V2 now has a real
  project-scoped Data workspace backed by the Shared Studio backend: qualified
  inventory/readiness, analysis versus strict ranges, durable acquisition and
  safe cancellation, explicit atomic data binding, persistent stale-draft
  identities, progressive provenance, and responsive desktop/390 px UI. Final
  evidence: 25 focused backend tests, 33 V2 unit tests, 3 archive lifecycle
  tests, and 6 real-backend browser tests passed. Ticket 54 is next.

- Ticket 27 — resolved (2026-08-02), new-adapter scope. Implemented the Binance
  Spot **Testnet** adapter behind the canonical `ModeAdapter` seam, split into
  four flat `runtime/` modules (`testnet_signing`, `testnet_rules`,
  `testnet_transport`, `testnet`). Network lives behind transport `Protocol`s
  verified in CI with `RecordedTestnetTransport`; `UrllibTestnetRestTransport`
  is a thin real seam not exercised in CI (Ticket 23 precedent). Dispatch uses a
  fail-closed decision table: definitive REJECTED for -2010/-1013/-1021/-2014/
  -2015/-1022/-1100/-1102; AMBIGUOUS (`ingress_item=None`→`OUTCOME_UNKNOWN`) for
  429/-1003/418/timeout/malformed-200/5xx and cancel -2011; local refusals
  (auth/generation/expiry, production endpoint, contradictory rules, disallowed
  aggressive) RAISE before any transport call. Idempotency via
  `managed_client_order_id` derived only from the managed order id. Generation
  ledger detects Testnet resets and refuses state splicing. `TestnetProfitEvidence`
  never qualifies production gates. The downtrend-recovery boundary is asserted
  as the runtime's real guarded result — a downtrend evaluates to
  `phase=ACTIVE`/`posture=REDUCE_ONLY` and correctly withholds a second bootstrap
  (no xfail). Verified: Ticket 27 suite 62 passed / 0 xfail; runtime 21–24
  regression 51 passed; ruff clean.

- Ticket 51 — resolved (2026-08-25), code-fix scope. Root cause of the
  implausible per-fold `XRPEUR`/`ADAEUR`/`SOLEUR` `flow_adjusted_return`
  magnitudes (~15,000x/~23,000x/~176x) is `panel_robustness.py::_spec_for`
  reusing one panel symbol's absolute-price grid `lower`/`upper` (calibrated
  for the proposed symbol, e.g. BTCEUR's `21064.5`–`67301.14`) verbatim for
  every other symbol. `sltp.py::StopTakeExit` derives its static stop-loss
  from that same absolute grid bound, and `fills.py::_resolve_stop` fills a
  triggered stop *at the configured stop price* regardless of how far the
  real market actually is from it — so a sub-1-EUR symbol's bootstrap
  position gets "sold" at a BTC-scale fictitious price on its very first
  bar. Confirmed harness-specific (not an engine-layer defect): the same
  low-price series through a self-scaled grid produces a plausible result.
  Fixed by rescaling a symbol's grid bounds to its own price whenever the
  declared grid belongs to a different symbol, preserving all non-price grid
  parameters. Regression-tested end-to-end through the real engine (no
  mocking) in `test_ticket17_panel_robustness.py`;
  `pytest gridlab/tests/test_ticket16_walk_forward.py
  gridlab/tests/test_ticket17_panel_robustness.py -q` → 42 passed;
  `gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py` → 12 passed.
  Tickets 44/50 untouched and unweakened. Full 60-month/5-symbol re-run and
  the Ticket 17 nine-gate table update are a deliberately deferred follow-up
  (see Ticket 51's Answer for the exact command).

- Ticket 23 — resolved (2026-08-25). Added `gridlab/src/gridlab/runtime/health.py`,
  an additive (not a parallel logging system) derivation layer over Tickets
  21/22's own durable evidence: secret-safe `DiagnosticRecord`s with an
  approved-field allowlist plus recursive redaction/canary scanning; nine
  independent `HealthDimension` signals computed from real
  `RuntimeProjection`/`BackpressureSnapshot`/`SafetyEvaluation` state
  (evidence-freshness reuses the safety layer's own representative
  request/response/venue-time clock-offset observation and 500ms freeze
  boundary rather than inventing a looser or event-loop-delay-based metric);
  a deterministic `IncidentRegistry` that dedupes repeated root-condition
  occurrences into one incident with a full open/acknowledge/recover/review
  lifecycle and reopen-on-recurrence; a `NotificationDispatcher` +
  `ExternalDeadManMonitor` with retry/dedup/escalation that is structurally
  unable to mutate canonical incident/health state from delivery outcome;
  and a bounded `DiagnosticRing` enforcing both record-count rotation and
  label-cardinality limits. Kept deliberately proportional: 8 new focused
  tests in `gridlab/tests/test_ticket23_runtime_health.py` (one to two per
  acceptance criterion) plus one backward-compatible optional-parameter
  addition to the shared `_ticket22_fixtures.safety()` builder. Honestly
  deferred: incident/diagnostic state is in-process (not a new durable SQLite
  table), no real notification transport is wired (Protocol + tested fake
  sink only), and no Studio timeline UI was built (out of this ticket's
  backend-only scope). Focused command
  `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket22_operator_commands.py gridlab\tests\test_ticket22_control_gateway.py gridlab\tests\test_ticket23_runtime_health.py -q`
  passed `47`.

- Ticket 24 — resolved (2026-08-25). Added the backend-only reconciliation case
  model in `gridlab.runtime.reconciliation` plus `SQLiteModeIsolatedRuntime.reconciliation_case(...)`
  so the online runtime now surfaces a complete structured case (expected vs
  observed facts, source, times, processing boundary, difference, state,
  materiality, deadline, resolution) for commands, orders, fills, fees,
  balances, allocation, permissions, limits, foreign activity, history, and
  shutdown classification. Planned/forced shutdowns stay fail-closed via
  `stop_state=INCOMPLETE`; Studio wiring remains deferred because there is
  still no existing runtime-to-Studio integration seam. Focused verification:
  `pytest gridlab/tests/test_ticket21_online_runtime.py
  gridlab/tests/test_ticket22_operator_commands.py
  gridlab/tests/test_ticket22_control_gateway.py
  gridlab/tests/test_ticket24_reconciliation.py -q` → 43 passed; ruff passed
  on the changed runtime/test files.

- Ticket 50 implementation — fixed the shared aggregation defect in
  `walk_forward._path_summary`: it multiplied `(1 + return)` across eight reset
  folds even though each fold reuses the same enforced 250 USDT allocation and the
  reset proof forbids cross-fold carry. `panel_robustness` then surfaced and summed
  those overflowed values across symbols. The fix switches to additive
  fixed-allocation aggregation (keeping the historical field names for contract
  compatibility). Focused regression coverage proves a synthetic 8-fold/5-symbol
  panel stays bounded at `80.0` instead of exploding; focused pytest command
  `.\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket17_panel_robustness.py -q` passed `40`.
- Ticket 50 full-scale re-run (2026-08-24) — regenerated the 60-month panel
  artifact (`analysis-reports/artifacts/ticket50-fullscale-verification.json`,
  wall clock 1199 s) against the fixed code. Exponent-scale overflow is gone
  (`ADAEUR` `4.28e34 → 185,557.45`; panel total `4.36e34 → 306,864.23`);
  `concentration.max_symbol_share` fell `0.981 → 0.605` (still over the `0.35`
  limit). Ticket 17's nine-gate verdict is **unchanged: 5/9, not passing**;
  `positive_realized_paired_cycle_evidence.value = -16.55` is byte-identical
  before/after (ledger-derived, never affected by the bug — a useful cross-check).
  **New finding:** `XRPEUR`/`ADAEUR`/`SOLEUR` still report implausible five/six-figure
  `expanding_return` values even under correct additive linking (e.g. `XRPEUR
  = 119,872` over just 8 folds, ~15,000 average return *per single fold*) — this
  cannot be a cross-fold defect (already fixed and regression-tested) and points to
  a separate single-fold execution/computation defect roughly inverse to unit price.
  Opened as Ticket 51 rather than expanded here since it's a different code path.
  Ticket 50 itself is resolved for its own scope (cross-fold linking fix + re-run +
  Ticket 17 verdict update).
- Ticket 51 — opened (2026-08-24) to find and fix the newly surfaced single-fold
  return-magnitude defect for low-unit-price panel symbols (`XRPEUR`, `ADAEUR`,
  `SOLEUR`), distinct from and downstream of Ticket 50's already-fixed cross-fold
  linking bug. Not started. Independent of Ticket 21/22.
- Ticket 21 — resolved (2026-08-24). Built `gridlab/src/gridlab/runtime/isolated.py`:
  a SQLite-backed mode-isolated store, bounded ingress sequencer with backpressure
  signals, atomic input→consequence→projection→outbox commit, durable command
  identities independent of venue-order state, a `ModeAdapter` contract plus
  deterministic fake adapter, and crash-at-any-boundary recovery that always lands
  in `FROZEN_READY` with no automatic dispatch replay. All 7 acceptance criteria
  met; `pytest gridlab/tests/test_ticket21_online_runtime.py -q` → 13 passed.
  Unblocks Ticket 22 (22-37 remain sequentially blocked behind it otherwise).

- Ticket 49 — **RESOLVED (2026-08-24).** The daily-analysis coverage gate plus a parallel analysis-tolerant production snapshot path (`gridlab.production-archive-analysis-snapshot.v1`, distinct dataset identity; verifies partition checksums but drops the strict minute-completeness assertion) made the panel computable at 60-month scale without touching the 1-minute strict `verified_ranges`/loader used by Ticket 19 strict replay. First genuinely-computed full-scale run (artifact `analysis-reports/artifacts/ticket49-fullscale-verification.json`, wall clock 1281 s) yields `provenance.computed = true`, `unverified_sections = []`, all five panel symbols `VERIFIED` over `2021-07..2026-06` — closing the long-standing Ticket 17 provenance blocker. **Ticket 17 nine-gate result on real default-config data: 5 met, 4 not met** (breadth 0/5, uncertain-evidence freeze violated, positive cells 3/9 + concentration 0.981, realized paired-cycle negative). Recorded honestly; no gate or constant weakened. **Integrity caveat:** the flow-adjusted/expanding economics magnitudes are implausible (up to 4.28e34 vs a sane stress-combined 0.219), a pre-existing `panel_robustness.py` aggregation defect Ticket 49 only surfaced — a follow-up ticket should fix it before the economic gates are re-judged.

- Ticket 49 — opened to resolve the real, evidence-backed blocker behind Ticket 17. Direct inspection of the synchronized production archive (2026-08-24) showed the panel symbols' 1-minute partitions **are** downloaded and checksum-`verified`, but strict `verified_ranges` are fragmented at identical month boundaries across all EUR pairs by genuine, sparse, official sub-daily gaps (e.g. BTCEUR 2023-03 is missing 81 of 44,640 minutes; the worst in-window month, 2021-08, misses 271 — all far below a full day). Panel window selection in `panel_robustness_jobs.py` required one 1-minute `verified_ranges` item to cover 60 months, a granularity Ticket 17 never analyzes, so it permanently failed a clean **daily** calendar closed. Ticket 49 introduces a declared daily-analysis-interval coverage gate (day admissible with ≥1 official minute; a zero-minute day is a genuine daily gap that still fails closed) matching Ticket 46's already-declared `1m -> 1d` resampling contract, leaving the 1-minute strict `verified_ranges` used by Ticket 19 strict replay untouched. This is the descriptive-analysis rule applied at the correct interval, not a weakening of the fail-closed posture. It then runs the full-scale 60-month artifact once and evaluates Ticket 17's nine gates against real evidence. If <4 of 5 panel symbols are daily-contiguous, that archive finding is recorded and `REQUIRED_MONTHS` is not lowered.

- Ticket 47 — opened as an independent product-integration effort: expose the real adaptive-grid engine through Studio's normal fixed/adaptive workflow, carry validated adaptive configuration through the typed backend contract and durable execution path, record epoch/recenter/order/inventory evidence, and provide polished setup/results/retry/accessibility UX. It does not resolve Ticket 17 or alter Ticket 46's archive/data-readiness boundary.

- Ticket 38 — Studio workflow hierarchy: experiments own setup and result interpretation; Runs, Compare, Data, Research jobs, and Evidence & audit are separate customer-facing research destinations.
- Ticket 39 — Evidence & audit consumes Ticket 16 walk-forward and Ticket 17 panel/regime/stress artifacts without duplicating backend decisions or granting promotion authority.
- Ticket 40 — Data becomes a typed, backend-owned dataset browser and analysis workspace with verified symbol/range selection, bounded price analytics, transparent readiness, and a future analytical regime-overlay seam.
- Ticket 18 — Candidate selection is reduced to bounded deterministic development search plus a separate read-only Studio handoff artifact; advanced Sobol/plateau optimization is deferred.
- Ticket 18 implementation — resolved by the deterministic candidate-selection backend and read-only Studio handoff in `77b72c2`; Ticket 20 remains blocked by Ticket 19.
- Ticket 40 implementation — resolved by the dataset workspace and Studio hardening series from `d1cc944` through `f4026f4` plus the 2026-07-30 handoff follow-up: Data and Experiments share one archive inventory, descriptive/strict boundaries stay explicit, storage accounting is split honestly, and refresh/synchronize paths re-read the archive without restart.
- Ticket 19 implementation — manifested native `1s`/trade evidence, conservative deterministic trade replay, derived-only `30s` diagnostics, and development fidelity reporting are resolved; Ticket 20 is now unblocked.
- Ticket 20 implementation — resolved by the atomic minute/event holdout evaluator, holdout-consumption/runner-up protection, and the Prepare/Seal/Transfer/Verify-Admit `SQLiteHoldoutPackageStore` boundary in `gridlab.research.holdout_package`, with a read-only Studio handoff review section and no Paper-start authority; full repository baseline (`python tools/verify_baseline.py`) accepted.
- Ticket 41 implementation — resolved by the durable Experiments-job boundary in `SqliteStudioRunStore`: one canonical execution per request, restart resume, progress/phases/elapsed time, cooperative cancellation, reattach-by-job-id, cache reuse keyed by stable request+dataset identity, a bounded 50,000-candle/45-day replay budget, Ticket 40-backed readiness and expected-candle display, and one consolidated Experiments progress surface; the old blocking backtest endpoints remain only as compatibility wrappers over the shared execution path.
- Ticket 42 — Experiments symbol-selection UX audit (`analysis/ui/experiments-workflow-analysis.html`) found a silent-fallback-to-BTCEUR bug when picking an archive-pending symbol, a redundant/dead editable Symbol field decoupled from the authoritative selection, and a Decision Insight card permanently hard-coded to a BTCEUR/100 example; ticket opened to make `selectedSymbol` the single source of truth, surface archive-pending selections explicitly instead of reverting silently, and make the Decision Insight card honest about (or reactive to) the real selection.
- Ticket 42 implementation — resolved: `syncSelectedDataset`/`selectProductionSymbol` no longer silently substitute a different symbol for an archive-pending selection (the requested symbol is kept, the existing "not synchronized" empty state now names it and offers a targeted sync action, and the dropdown groups "Ready locally"/"Needs synchronization" options); the "01 Market & data" Symbol field is disabled/read-only in production mode so it can never diverge from the authoritative selection; and the Decision Insight card now recomputes from the real selected production symbol and replay-start price (synthetic mode keeps its original fixed illustrative example, since making an arbitrary synthetic symbol reactive was found to produce invalid backend requests during initial load). Full frontend typecheck/unit tests (21/21, incl. 3 new regression tests)/build/browser suite (10/10 executed) pass.
- Ticket 15 — gap-checked before implementing since the durable adaptive-research-job boundary (`ResearchJob`, `SqliteStudioRunStore`, backend restart resume, identity binding, causal-evidence overlay browser, net-long/250 USDT validation-vehicle copy) turned out to already be built and covered by `tests/browser/ticket-15-resumable-research.spec.ts`. The one confirmed gap: the frontend fetched the research-job list once on mount but never polled progress for a job that was already `RUNNING`/`QUEUED`/`RESUMABLE` when the browser (re)loaded, so "reconnect without rerunning" only worked for jobs created in the same session. Fixed by adding a mount-driven reconnect poll (`activeResearchJob`/`activeResearchJobIds` in `App.tsx`) independent of the existing creation-time poll in `startAdaptiveResearch()`; one new regression test added; full typecheck/unit tests (22/22)/build/browser suite (10/10 executed) pass. No backend/contract changes.
- Ticket 43 — remaining secondary UX findings from the Experiments audit (F4 triplicated archive/dataset metadata, F5 non-reactive workflow stepper, F6 misleading "PENDING" badge, F8 locale-dependent numeric input, F10 raw inline SHA-256 hashes) resolved: removed the duplicate `ProductionSetupGuidance` metadata block (folding its one unique "Catalog snapshot" fact into the existing "Why this verified range is selectable" panel); added a `setupBlocked` state to `WorkflowSteps` with distinct styling/copy when production mode has no selected/verified dataset; reworded the archive badge to always read `Archive <STATUS>`/"Archive status loading…" instead of a bare job-like `PENDING`; rewrote `NumberField` as a controlled text input tolerating comma decimal input while always displaying/emitting dot-formatted numbers; added a new `IdentityValue` component that visually truncates long hashes via CSS ellipsis (keeping the full value in the DOM for accessibility/test-query correctness) with a "Copy"/"Copied" clipboard button, applied to the technical-provenance and archive-maintenance/technical-evidence panels. Five new regression tests added; full typecheck/unit tests (26/26)/build/browser suite (10/10 executed) pass. `analysis/ui/experiments-workflow-analysis.html` updated — all ten findings (F1–F10) from the original audit are now resolved.
- Research workflow audit (2026-08-01) — a read-only QA/reliability audit of the implemented backtest, data-analysis, Experiments, and research workflows (Tickets 15-20, 40-42) was produced at `analysis-reports/research-workflow-audit.md` before starting the Ticket 21 runtime track. All automated suites passed at commit `aadfb36` (54 backend, 33 targeted gridlab, 26 frontend unit, 10 browser), but shape-only test coverage was found to hide five confirmed defects: D2 (critical) Ticket 17's entire panel/regime/adverse-execution artifact is a hardcoded fixture; D1 (high) Ticket 16's `flow_adjusted_return` divides by the fixed 250 USDT constant while using the request's real `initial_cash` in the numerator; CD-1 (high) Ticket 42's symbol-desync fix is incomplete because `refreshPanel` and the Data->Experiments handoff still revert a pending symbol; CD-2 (medium) the Decision Insight card can show a stale symbol's grid while claiming it reflects the current selection; plus D3 and nine lower-severity polling/cancellation/race risks (LR-1..LR-9). Verdict: BLOCKED - FIX REQUIRED BEFORE USER VALIDATION, scoped to research evidence and the Experiments symbol paths; explicitly not blocking Ticket 21.
- Ticket 44 — opened to fix the three small, mechanical audit defects (D1, CD-1, CD-2) on a bug-fix branch. D1 is resolved by failing closed: `walk_forward_evidence` now validates that the spec's `initial_cash` equals the declared 250 USDT common allocation and raises rather than silently scaling returns, which makes the artifact's pre-existing "PASSED: common 250 USDT allocation denominator" gate reason a checked fact instead of an unverified assertion. CD-1/CD-2 are resolved in `App.tsx` by passing `allowMissingSymbol` from the two remaining `syncSelectedDataset` call sites and by clearing the Decision Insight state on early return so the card hides instead of misrepresenting a stale selection.
- Ticket 45 — opened separately for D2 because replacing `panel_robustness.py`'s fixture with computed evidence is large, design-heavy work rather than a mechanical fix. Plan staged as: (1) make the fixture honest in the contract and UI before making it real, (2) real per-symbol panel breadth via the Ticket 16 walk-forward machinery, (3) real past-only `ema-slope-v1`/`expanding-quantile-v1` regime classification with honest coverage reporting, (4) the five adverse-execution settings as actual re-runs, (5) real concentration shares and buy-and-hold attribution — all under an explicit execution budget reusing the Ticket 15/41 durable-job machinery. The decisive acceptance criterion is that two materially different configurations must produce materially different evidence, the exact property shape-only tests failed to check. Blocked by Ticket 44 so the corrected return denominator is not baked into every regime cell.
- Ticket 45 Stages 2–5 — the fixture is deleted. `panel_robustness.py` is rewritten around three named derivation paths (real walk-forward per panel symbol, past-only regime attribution over one contiguous canonical run, and adverse re-runs), and contains no literal economic constant. Two new modules carry the parts that had never actually existed: `research/regime_classifiers.py` implements `ema-slope-v1` and `expanding-quantile-v1` as genuinely past-only classifiers that return no label rather than guessing on short history, and `research/adverse_execution.py` defines the five stress transforms. Three of those five were previously silent no-ops, which only an empirical binding probe revealed: `SlippageConfig` never applies to a grid because resting limit orders are neither market nor triggered-stop fills, `FillConfig.participation` is a fraction of bar volume so a constant never binds, and lagging prices does nothing to a static grid. They are now modelled as an aggressive maker-leg cost, a participation fraction derived from order size against median volume, and wick compression that changes which levels are reachable. Attribution is taken from the trade ledger's exact `closed_at`/`pnl` rather than the 500-point downsampled equity curve, and fails closed when the 1,000-trade ledger cap truncates. `provenance` is three-state (`computed_sections`/`unverified_sections`), `computed` means every required section came from real execution rather than every cell being populated — calendar completeness is a separate gate — and `candidate_selection.py` imports the required-section list from the producer so the two cannot drift. 32 new tests, including the previously vacuous config-sensitivity assertion made real by stripping config-hash echoes before comparing. Ticket 17 stays unresolved: the Studio still sends one symbol, so the route correctly returns `computed: false` and candidate selection refuses eligibility until Stage 6 resolves the frozen five-symbol EUR research panel (`panel_robustness.PANEL_SYMBOLS`, a subset of the ten-symbol `FROZEN_EUR_SYMBOLS` archive) backend-side, which needs a declared 1-minute-to-daily resampling contract and the durable Ticket 15/41 job machinery.
- Ticket 46 — opened for Ticket 45 Stage 6, the one gap Stages 2–5 deliberately left. `panel_regime_adverse_evidence` takes `panel_data` from its caller and the Studio sends one symbol, so the route fails closed at `computed: false` and Ticket 17 stays unresolvable in the product. Two real obstacles, neither mechanical: the production archive is 1-minute partitions and 60 months x 5 panel symbols is ~2.6M bars each, so resampling has to become a declared contract with its own dataset identity rather than an implementation detail; and a full daily artifact measured 139 s, which is why the producer already reports `durable_job_required` and already accepts `progress`/`should_cancel` — the Ticket 15/41 durable wiring is what is missing. Blocked by 45.
- Ticket 48 — opened during the Grid Lab corrective-implementation session's Phase 8 audit: turnover, completed paired rung cycles, and terminal disposal are not yet exposed as `GridLabRunEvidence` fields for a single Grid Lab run (transitions/reasons, per-epoch inventory, gates, and provenance completeness were already correct and required no new work). Candidate eligibility is explicitly excluded from this ticket's scope — it is a panel-level (Ticket 18/20) concept blocked on the still-unresolved Ticket 17/46 evidence, and adding a locally-computed eligibility flag to single-run evidence would conflate single-symbol replay with panel-level promotion authority. Not started.
- Ticket 48 implementation — resolved with fill-ledger turnover, an identity-bound engine bridge to the canonical Ticket 08 `AllocationProjection.completed_cycles`, exact-decimal terminal holdings, generated OpenAPI/TypeScript contracts, and backend-only Grid Lab rendering. Fixed runs expose genuine completed cycles; adaptive runs with an unresolved virtual pair fail only that section closed as `unbound_paired_order_obligation`. Missing, computed-zero, and unavailable evidence remain distinct; candidate eligibility and Ticket 17/18/20 gating are unchanged.
- Ticket 46 implementation — resolved on branch `ticket-46-panel-dataset-backend` (commit `51da592`, not merged to `main`): a new backend-owned Ticket 17 durable-job family on `SqliteStudioRunStore`, backend resolution of the canonical five-symbol research panel plus the proposed symbol when distinct, a declared deterministic `1m -> 1d` resampling contract with its own series identities and explicit gap metadata, fail-closed recorded reasons for symbols that miss the required 60-month window, and Studio polling/cancel/reattach for the new job. The five-vs-ten decision is explicit and evidence-backed: a live 2026-08-02 Binance coverage check showed only `PEPEEUR` lacks the required 60-month window, but breadth remains on the canonical five-symbol `PANEL_SYMBOLS` because Ticket 17 names that panel specifically and ten would roughly double an already-durable run for no acceptance-criteria gain. Verification includes an exact real-path route test through `create_production_snapshot_manifest()` + `load_production_snapshot_candles()` + `resample_panel_minutes()` + `panel_regime_adverse_evidence()` against a realistically fixtured production archive — but that test runs with reduced walk-forward calendar constants (`REQUIRED_MONTHS=14`, not the declared production `60`), so no full 60-month/~2.6M-bar-per-symbol production execution has actually been run, and no browser/live-Studio verification has been performed (`test:browser` needs a live backend not available in this environment). Ticket 46's plumbing acceptance criteria are met at that scale; Ticket 17 stays unresolved — its nine gates are evidence outcomes for a specific candidate's run, not implementation milestones, and no candidate's evidence has been produced and checked against them yet.
- Ticket 21 implementation — resolved in `898775d`: added `gridlab.runtime` as the mode-isolated fake online-runtime seam with a bounded ingress sequencer, authoritative SQLite writer, atomic projection/outbox processing, durable managed command identities/lifecycles, a `ModeAdapter` contract plus deterministic fake adapter, and crash-boundary recovery that always finishes `FROZEN_READY` without automatic dispatch replay. Focused verification: `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py -q` (13 passed).
- Ticket 22 implementation — resolved (commits `8757c1a`, `7468124`, `da255b0`): extended Ticket 21's `SQLiteModeIsolatedRuntime` (not a second store) with a durable `runtime_operator_commands` audit lane and `admit_operator_command`/`confirm_operator_command`, reusing Ticket 10's `evaluate_operator_controls` for Pause/Resume/Operator Stop/Emergency Stop; Pause/Emergency Stop apply immediately ahead of queued ordinary ingress work, Resume/Operator Stop/the new bespoke `START` (filling Ticket 21's deliberate `FROZEN_READY`-with-no-auto-resume gap) require preview + a later confirm. Added a new `gridlab.runtime.gateway.ControlGateway` (kept in `gridlab`, not `gridlab-studio/backend`, because the Control gateway per `docs/domain/online-runtime/CONTEXT.md` is explicitly loopback/SSH-tunnel infrastructure, not the public Studio browser API) enforcing session/CSRF/origin/scope/role before ever forwarding into the runtime's own admission path. Deferred/simplified and recorded in the ticket Answer: allocation scope is gateway-only (the runtime has no allocation concept yet), `golden_replay_cases`/three of five resume gates are fixed attestations pending future live subsystems, and no HTTP/wire transport was built (in-process API only). Verification: `.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket22_operator_commands.py gridlab\tests\test_ticket22_control_gateway.py -q` (39 passed), including real-thread concurrency races and all six required adversarial categories (duplicate/expired/wrong-environment/concurrent/unauthorized/ambiguous) at both the runtime and gateway layers.
- Ticket 51 full-scale re-run completed — the previously-deferred `analysis-reports/artifacts/ticket51-fullscale-verification.json` (BTCEUR, 2021-07..2026-06, provenance.computed = true, zero unverified_sections) confirms the fix: economics.flow_adjusted_total_result.value = 7.38 on denominator = 1250.0 (about 0.6% panel-wide), a fully plausible order of magnitude, replacing the prior 306,864.23 (Ticket 50-only) and 4.36e34 (pre-Ticket-50) figures. Ticket 17's nine-gate table updated in a new "Update — 2026-08-25" section: verdict unchanged at 5/9 (not passing) on the same pre-existing structural grounds (breadth, positive-cell count, concentration, realized paired-cycle sign, uncertain-evidence freeze), independent of the now-fixed magnitude defects — no gate or constant weakened.

- Ticket 25: Added injectable public-market-data capture/normalization with deterministic fake-source tests; no live Binance socket wiring.

- Ticket 26 -- partial (5 of 9 criteria met, coordinator-verified): built a standalone `gridlab.runtime.paper` module -- typed order/fill/balance/evidence records labeled `PAPER_SIMULATED`, a `PaperSimulationEngine` with conservative trade-through/queue-ahead/participation-cap/non-reusable-liquidity fill logic (a real double-counted-liquidity defect was found and fixed across resting orders sharing one market event), cancel-does-not-unfill, duplicate/gap fail-closed handling, one adaptation-guard fixture (confirmed-downtrend refuses new buys), and a snapshot/restore + deterministic-replay round trip. Not yet done: real fee/balance-ledger debits, reconciliation wiring to Ticket 24, the remaining four adaptation-state fixtures, rate-limit/ambiguous-command fixtures, and plugging the engine into `gridlab.runtime.isolated` as a `ModeAdapter`. Left `ready-for-agent`, not `resolved`.

- Ticket 26 -- resolved (all 9 criteria now met, coordinator-verified after reverting one broken intermediate agent attempt): completed the remaining scope on top of the prior partial state -- a real base/quote balance ledger debited/credited per fill under the project's existing Binance-shaped fee-asset convention (BUY fee in base, SELL fee in quote), a typed ReconciliationCase wired to Ticket 24's exact pattern (paper is self-consistent by construction), all five grid adaptation states fixtured (confirmed-downtrend, confirmed-uptrend, ranging/neutral, insufficient-evidence fail-closed, recovery/re-arm), rate-limit refusal past a configured open-order threshold, ambiguous wildcard-cancel-pattern rejection, and a PaperModeAdapter implementing the same ModeAdapter Protocol as Ticket 21's fake-venue adapter so Paper is now selectable through the identical runtime entry point. 17/17 Ticket 26 tests pass; full Ticket 20-29 sweep has no regressions.

- Ticket 97 — resolved (2026-11-29). Durable cancellation now seals an
  in-flight completed or failed trial and closes the remaining unfinished trial
  ledger atomically. Stale stage saves and terminal full-job rewrites are
  rejected, startup repairs legacy cancelled jobs, and sealed artifact identity
  is preserved. Ticket 97 focused regressions (10/10), the Ticket 64 store
  cancellation case, Ticket 76 process-pool cancellation, Ticket 95 250 ms
  polling, and Ruff pass. Broader compatibility tests retain confirmed
  integration-base failures in reviewed-plan identity and the missing
  `_compact_mapping` import. See [Ticket 97](issues/97-preserve-terminal-search-cancellation-consistency.md).
- Ticket 98 — resolved on `codex/ticket-98-dead-worker-recovery`, based on the
  Ticket 97 integration base. Worker replacement now restarts dispatch against
  the authoritative slot table, dequeues only after a successful pipe send, and
  reports exhausted startup/idle failures without trial attribution. Deterministic
  lifecycle faults, Ticket 96 transport guarantees, 1/2/4-worker real-spawn
  artifact parity, focused durable-search cases, and staging cleanup passed. A
  real staged-search test remains environment-blocked by workstation/source
  capacity identity before worker startup; no gate was bypassed. See
  [Ticket 98](issues/98-repair-dead-search-worker-recovery.md).
- Ticket 99 — resolved on `codex/ticket-99-truthful-search-diagnostics`, based
  on the integration base containing Tickets 97 and 98. Search diagnostics now
  distinguish priority attribution from removable wall time, process-lifetime
  from per-trial memory, and worker execution from post-receipt coordinator
  processing. Staged process/message/timing summaries use documented sum/max
  aggregation and retain no cumulative trial timing copies. The reduced-scale
  three-trial/two-stage service fixture measured 7,299 bytes / 29 SQL writes for
  BROAD_EXPLORATION and 5,968 bytes / 20 writes for LOCAL_REFINEMENT. Focused
  Ticket 99, 76, 86, 95, 97, 98, and selected 64 tests passed; known 64/78
  admission-fixture compatibility failures are recorded
  in the ticket. Fast-forward merged locally into
  `codex/regime-aware-research-studio-migration` at `5b04b771`; not pushed. See
  [Ticket 99](issues/99-make-search-diagnostics-truthful-and-bounded.md).

- [Ticket 137 — Bind Search projects to returned job IDs](issues/137-bind-search-job-ids.md) — resolved on `codex/ticket-137-bind-search-job-ids`; fresh creation, active reuse, and cache hits now bind the exact durable job ID in the existing SQLite transaction. Focused store and route regressions passed; no production Search worker ran and the capacity guard remains fail-closed.
- [Ticket 138 — Make project PATCH transactional and protect references](issues/138-transactional-project-patch.md) — resolved on `codex/ticket-138-transactional-project-patch`; store-level `BEGIN IMMEDIATE` compare-and-swap and reference-write guards are covered by 10 focused fixture/store tests. A fixture-backed Search bind route passed; no Search capacity or economic qualification is claimed.

## Research Studio consolidation continuation — Tickets 52–67

These tickets do **not** introduce a second product specification or replace the
resolved implementation history above. They implement the already accepted
Operator Studio and regime-aware research requirements as a follow-up migration
over the existing backend and resolved Tickets 15–20 and 38–48. The FastAPI and
`gridlab` boundaries remain authoritative; the browser remains a typed evidence
renderer and orchestrator.

Canonical frontend vocabulary for this continuation:

- **Classic Studio frontend** — the current dark/sidebar Operator Studio frontend
  containing the established Research destinations and Operations workspace.
- **Research Studio V2 frontend** — the independently structured, sketch-aligned
  Research frontend organized around Data, Research, Results, and Candidates.
- **Shared Studio backend** — the existing FastAPI, durable-store, `gridlab`, and
  evidence authority consumed by both frontends during migration. “From scratch”
  refers to the Research Studio V2 frontend structure, not this backend.
- **Research frontend cutover** — the parity-gated switch that makes Research
  Studio V2 the primary Research workspace.

Ticket 52 established the shared Research project backend and an interim Classic
Studio frontend proof. That proof is not the target Research Studio V2 visual
shell. Tickets 62 and 63 established and refined the independent V2 frontend
foundation. The approved light guided-shell direction is recorded in
[`research-studio-v2-ui-contract.md`](research-studio-v2-ui-contract.md).
Tickets 53–61 target V2 and follow that shared UI contract. Tickets 52, 62, 63,
and 53 are resolved; Ticket 54 is the next unblocked implementation ticket.

The target workflow is:

`Data -> Research -> Results -> Candidates -> later Qualification`

Fixed and legacy price-drift grids remain explicitly labelled benchmarks. They
are not alternative primary strategy families. Existing Research routes remain
available until Ticket 61 proves parity and retires only their superseded UI
paths.

### Ticket sequence

The sequence below preserves the planning narrative as it was written. Its
planning-time “next” language is historical; the current ticket files and the
status snapshot above are authoritative for today’s frontier.

- [Ticket 52 — Establish the Research project spine](issues/52-establish-research-project-spine.md) — resolved; shared backend plus interim Classic proof.
- [Ticket 62 — Establish the Research Studio V2 frontend](issues/62-establish-research-studio-v2-frontend.md) — resolved and merged; independent V2 frontend foundation at `/research-v2/`.
- [Ticket 63 — Refine the Research Studio V2 guided shell](issues/63-refine-research-studio-v2-shell.md) — resolved; approved visual/interaction foundation.
- [Ticket 53 — Bind Data selections to Research projects](issues/53-bind-data-selection-to-project.md) — resolved; first real Data/project slice inside Research Studio V2.
- [Ticket 54 — Deliver guided regime-aware configuration](issues/54-guided-regime-aware-configuration.md) — resolved; backend-owned catalogue, immutable project/data-bound configurations, and V2 Guided/Advanced workflow.
- [Ticket 54A — Add conditional configuration disclosure](issues/54a-conditional-configuration-disclosure.md) — resolved; backend-owned activation rules and accessible Guided/Advanced progressive disclosure.
- [Ticket 55 — Store and reuse identified benchmark results](issues/55-stored-benchmark-registry.md) — resolved; exact backend cache identity, durable execution, V2 benchmark UI, and historical/unverified drift evidence.
- [Ticket 55A — Harden benchmark project isolation and identity semantics](issues/55a-benchmark-integrity-cleanup.md) — resolved; cleanup before durable parameter search.
- [Ticket 56 — Configure and execute durable parameter search](issues/56-durable-parameter-search.md) — resolved; bounded Decimal/engine-boundary consistency cleanup verified.
- [Ticket 64 — Repair durable research-job lifecycle and reviewed-plan execution](issues/64-repair-research-job-lifecycle.md) — resolved and merged (`0bc1eab`).
- [Ticket 65 — Restore benchmark economic comparability and cache identity](issues/65-restore-benchmark-comparability.md) — resolved and merged (`d9764b2`).
- [Ticket 66 — Enforce search-domain and executed-identity semantics](issues/66-enforce-search-domain-and-execution-identity.md) — resolved and merged (`aec38e1`).
- [Ticket 67 — Qualify Ticket 56 end to end](issues/67-qualify-ticket56-end-to-end.md) — `wontfix`; user declined a separate qualification effort.
- [Ticket 57 — Consolidate completed work in Results](issues/57-unified-results-workspace.md) — resolved on `codex/ticket-57-results-workspace` and merged into the Ticket 68 integration branch.
- [Ticket 68 — Surface live research progress and runtime estimates](issues/68-live-research-progress-feedback.md) — resolved; durable replay heartbeats, range-scaled estimates, and truthful V2 activity states verified.
- [Ticket 58 — Add the interactive grid and trade evidence explorer](issues/58-grid-trade-evidence-explorer.md) — resolved and locally integrated at `13f859b`; canonical partial fills and explicit unavailable-cycle states passed focused backend and V2 verification.
- [Ticket 59 — Integrate comparison, robustness, and audit evidence](issues/59-comparison-robustness-evidence.md) — **resolved** on `codex/ticket-59-robustness-evidence`; archive-derived calendar readiness, current-workstation bounded Search, two actual candidate-bound computed Ticket 17 artifacts, durable reconnect/exact reuse, gate presentation, and per-summary-cell upstream audit navigation passed focused and real-backend browser verification. Both candidates correctly failed economic gates; Search comparison explicitly excluded summaries whose paired-cycle provenance was unverified. See the latest Ticket 59 Answer and the appended research workflow audit.
- [Ticket 60 — Record candidate decisions and prepare handoff](issues/60-candidate-decision-handoff.md) — resolved; complete-family decisions, reviewed inspection history, and immutable preparation-only handoff. Current campaign exposure and research gates still fail closed; this is software acceptance, not qualification.
- Ticket 59 follow-up: the two bounded Search results were excluded from Compare
  for both unavailable paired-cycle evidence and dirty-source provenance. The
  full identities and reproduction are in the [follow-up report](../../analysis-reports/ticket-59-follow-up-paired-cycle-provenance.md);
  Ticket 59 itself remains resolved.
- [Ticket 61 — Prove parity and retire replaced Research routes](issues/61-migration-parity-retirement.md) — resolved with the user-approved Search limitation; Classic parity and capacity qualification were waived, and the capacity guard remains fail-closed.
- [Ticket 112 — Align canonical paired-cycle obligations with venue-accepted rung prices](issues/112-align-canonical-paired-cycle-obligations-with-venue-accepted-rung-prices.md) — **resolved and integrated** at `095d9c8f7108b1c950557599f0376d97901f5e64`. The possible archive-wide holdout-summary exposure is transferred to Ticket 114 and is not a Ticket 112 blocker.
- [Ticket 115 — Preserve side-specific activation-rung prices in canonical grid plans](issues/115-preserve-side-specific-activation-rung-prices.md) — resolved after local integration and operator closeout; follows Ticket 112 and supplies Ticket 108's accepted-order price contract. The exact plan retains directional prices and v1 replay remains frozen where needed. Ticket 108 still owns its online order producer and economic persistence.
  - [Ticket 117 — Emit exact canonical grid order decisions for historical and online execution](issues/117-emit-exact-canonical-grid-order-decisions.md) — resolved on the isolated feature branch at `ba392581ffcc36a54db79ca395686f3a961e6d64`; its feature branch tip `fe44259` is in the current `main` history. The additive exact producer and opt-in historical adapter cover initial and full-cycle decisions, canonical adaptation/transition safety, and direct producer parity. Ticket 108 still owns actual online-runtime consumption and parity before Paper effects, plus SQLite economic recovery.
- [Ticket 113 — Preserve walk-forward parameter-selection and evaluation integrity](issues/113-preserve-walk-forward-parameter-selection-and-evaluation-integrity.md) — resolved and locally integrated at `201fb11d2729a26b452fc655fafcdece5e8abea6`; implementation commits `2a65cf7b9ef24f2934630c123a6625436862fd2b` and `1a0caf7`.
- [Ticket 114 — Prevent historically exposed ranges from qualifying as unseen holdouts](issues/114-prevent-reuse-of-historically-exposed-range-as-unseen-holdout.md) — ready-for-human proposal only; now records the Ticket 112 legacy audit-summary exposure as unverified metadata. It depends on resolved Tickets 101 and 103, blocks no current ticket, and is separate from approved corrective work.

Tickets 64–66 are resolved and merged. Ticket 67 is closed `wontfix` by user
decision. Ticket 56's bounded closure cleanup is resolved, and Ticket 57 is
resolved and merged into the Ticket 68 integration branch. The original
instruction not to start Tickets 58–61 until their dependencies were ready is
preserved as planning history; those dependencies are now resolved and the
current frontier is recorded above. Do not erase that historical context when
updating future snapshots;
then work the dependency frontier in order. Each agent must
read `AGENTS.md`, this map, the complete ticket, `CONTEXT-MAP.md`, and the relevant
domain documents plus `research-studio-v2-ui-contract.md`, claim only an
unblocked ticket, preserve unrelated work, run focused verification, and append
an evidence-backed `Answer` before resolving it.

## Grid Studio V2 audit follow-up — Tickets 90–93

The 2026-09-14/17 deep implementation audit confirmed that the current V2
research workflow is real but not a complete evidence product. Tickets 58–61
remain the primary product frontier. The following independent tickets capture
additional work identified by the audit and do not replace or duplicate those
feature tickets:

- [Ticket 90 — Restore deterministic V2 verification gates](issues/90-restore-deterministic-v2-verification-gates.md) — resolved; repairs the browser fixture request matching and durable benchmark-reuse synchronization. Ticket 58 remains the owner of selected-result cache scope and the Results-port guard.
- [Ticket 91 — Add persistent V2 durable-job visibility](issues/91-add-persistent-v2-durable-job-visibility.md) — resolved (2026-09-19); the V2 header now reads a bounded project-scoped summary from the existing durable store, distinguishes lifecycle/terminal states, preserves stale/reconnecting truth, and reattaches benchmark/search work across navigation and refresh.
- [Ticket 92 — Complete research-capacity qualification and bound unsupported workloads](issues/92-complete-research-capacity-qualification.md) — resolved (2026-09-19); final capacity status is **BOUNDED**, with backend admission limits for canonical replay/search, compact orchestration separated from economic replay, and the full 10,000-trial canonical workload explicitly **UNQUALIFIED**.
- [Ticket 93 — Synchronize V2 readiness documentation and tracker status](issues/93-synchronize-v2-readiness-documentation.md) — resolved (2026-09-20); aligns the V2 contract, README, map, status matrix, and ADR/documentation limitation.

Tickets 90–93 have no implementation blockers and can proceed independently; Tickets 90–92 are resolved and Ticket 92 is resolved as a bounded qualification decision. Ticket 93 is the remaining documentation follow-up in this sequence.
They must preserve backend authority, canonical accounting, immutable evidence,
strict replay, project isolation, and the research-only boundary. The primary
V2 feature sequence remains `58 -> 59 -> 60 -> 61`; Ticket 59 is resolved and
merged into `codex/regime-aware-research-studio-migration` at
`d5579ee8055b72ae05519ff1f11b59563d018315`. Ticket 58 is resolved and
integrated at `13f859b`, as are Tickets 112 and 113. Ticket 60's software
acceptance is resolved on its continuation branch. Its closing merge belongs on
the research integration branch; current campaign eligibility remains a separate
fail-closed research decision. See its final Answer and verification report.

### Current status snapshot

The older sections of this map retain historical planning narrative. For the
current checkout, the ticket files and this snapshot are authoritative:

- Ticket 58 is **resolved and integrated** at `13f859b`; Ticket 59 is **resolved and merged** at
  `d5579ee8055b72ae05519ff1f11b59563d018315`. Ticket 118 supersedes the older
  calendar with 44 source months, 34 development months, and 10 reserved months;
  the reserved interval remains exposed under Ticket 114. Ticket 60 resolves the
  software workflow without granting qualification. Ticket 61 is the next V2
  frontier after the closing integration merge.
- Ticket 112 is **resolved and integrated** at
  `095d9c8f7108b1c950557599f0376d97901f5e64`. The possible legacy
  audit-summary exposure is handled separately by Ticket 114 and does not block
  Ticket 112. Ticket 58 delivered the downstream rendering of the two independent
  unavailable states.
  Ticket 113 is resolved and locally integrated. Ticket 60 owns the Candidates
  decision workflow and exact evidence lookup. Ticket 114 is resolved and
  integrated; its exposure finding remains authoritative for current
  qualification and must not be weakened to close a software ticket.
  Ticket 116 is resolved for production-archive inventory and explicit repair
  execution. Remaining archive findings are documented; no research restarted.
- Tickets 62–66, 68–92 are resolved; Ticket 67 is `wontfix` by user decision.
- Ticket 79's three-sample raw capacity run was refreshed against the current
  workstation/source/dependency identities for Ticket 59; Ticket 92 remains
  **BOUNDED** and owns the current admission decision. Its synthetic capacity
  workload is separate from Ticket 59's checksum-verified production archive.
- Tickets 90–93 are audit follow-up tickets and are all resolved in the current
  snapshot; Ticket 92 remains **BOUNDED** rather than generally qualified.
- Tickets 94–95 are the lean correctness/performance follow-up from the
  2026-09-27 backtesting-efficiency analysis. Ticket 94 is resolved and merged
  into the integration branch; Ticket 95 is resolved after one controlled
  512-trial baseline/after comparison retained a measured cancellation-polling
  optimization. The after-run improved 34.808% but still missed the 900-second
  target by 7.774x. They support but do not replace or reorder the V2 product
  sequence `58 -> 59 -> 60 -> 61`.

## Lean research correctness and performance follow-up — Tickets 94–95

The follow-up intentionally avoids a broad optimization program. It first fixes
the observed derived-interval identity and structurally inactive fixed-range
admission defects, then permits one measured optimization only when the current
bounded production workload improves by at least 10% end to end with unchanged
economic and lifecycle evidence.

- [Ticket 94 — Preserve derived-interval identity and reject inactive grid ranges](issues/94-preserve-derived-interval-identity-and-reject-inactive-ranges.md) — resolved and merged into the integration branch.
- [Ticket 95 — Profile and reduce bounded-search waste](issues/95-profile-and-reduce-bounded-search-waste.md) — resolved (2026-11-29); retained the measured cancellation-polling optimization after a 34.808% wall-time reduction with equivalent normalized evidence.
- [Ticket 96 — Diagnose and restore reliable Windows spawn-pool execution](issues/96-diagnose-and-restore-reliable-windows-spawn-pool.md) — resolved (2026-11-29); the pipe transport and bounded failure handling are verified on the post-reboot workstation.

The execution order is `94 -> 95`. Tickets 58 and 59 remain independently
available on the primary V2 frontier. Ticket 95 may close with measurement only
when no single avoidable component accounts for at least 10% of wall time; it
must not introduce speculative infrastructure to manufacture a speedup.

## Research throughput and scale continuation — Tickets 69–79

Tickets 69–79 implement the measured performance program for regime-aware
replay, durable evidence, and parameter search. They do not weaken canonical
accounting, strict replay, provenance, candidate hard gates, or holdout
isolation. A compact early-stage outcome is still immutable evidence; complete
high-fidelity evidence remains mandatory for finalists.

The diagnosis motivating this continuation found quadratic regime-transition
history scans, roughly 344 MB of embedded JSON for one 93,000-bar trial, tens of
thousands of repeated blocked-posture records, full-payload heartbeat rewrites,
serial trial execution, and lexicographic prefix enumeration. Optimize those
causes in dependency order; do not begin by adding parallel workers around the
pathological workload.

### Ticket sequence and blocking frontier

- [Ticket 69 — Evaluate regime transitions in linear time](issues/69-evaluate-regime-transitions-in-linear-time.md) — resolved; bounded transition state and focused parity/performance evidence are recorded; merged as `495d479`.
- [Ticket 70 — Compact repeated transition-posture evidence](issues/70-compact-transition-posture-evidence.md) — resolved; compact posture evidence and focused equivalence/size evidence are recorded; merged as `f737fd0`.
- [Ticket 71 — Reject statically infeasible trials before replay](issues/71-reject-statically-infeasible-trials.md) — resolved; static feasibility rejection and focused regression evidence are recorded; merged as `fbb1c56`.
- [Ticket 72 — Expand a lightweight durable research-progress seam](issues/72-expand-lightweight-research-progress-seam.md) — resolved; compact lifecycle persistence, legacy backfill, restart/cancellation/heartbeat races, and timing evidence are recorded above.
- [Ticket 73 — Migrate trials to immutable result artifacts](issues/73-migrate-trials-to-immutable-result-artifacts.md) — resolved; blockers 70 and 72 are resolved.
- [Ticket 74 — Contract embedded research-result payloads](issues/74-contract-embedded-research-result-payloads.md) — resolved; merged as `f41f4ae`.
- [Ticket 75 — Reuse preprocessing and exact trial results](issues/75-reuse-preprocessing-and-exact-trial-results.md) — resolved; exact content-identified preprocessing and immutable trial-artifact reuse are verified.
- [Ticket 76 — Run bounded process-parallel research search](issues/76-run-bounded-process-parallel-search.md) — resolved; bounded deterministic process execution, artifact handoff, cancellation, restart, failure, parity, and Windows-spawn evidence are recorded above; merged as `0653d7c`.
- [Ticket 77 — Add a parity-proven compiled GridLab kernel](issues/77-add-parity-proven-compiled-gridlab-kernel.md) — resolved; merged as `723e8f1`.
- [Ticket 78 — Stage deterministic parameter search](issues/78-stage-deterministic-parameter-search.md) — resolved; deterministic staged generation, hard-gated neighborhood refinement, holdout isolation, compact trial outcomes, durable reuse, finalist evidence boundaries, and V2 stage visibility are verified above.
- [Ticket 79 — Qualify multi-year research capacity](issues/79-qualify-multi-year-research-capacity.md) — resolved; implementation `d7bb61f`, no-ff merge `c292464`; capacity is partially qualified with missed heartbeat/metadata budgets and unqualified full staged canonical replay.

For one-by-one Luna execution, use this safe serial order:

`69 -> 70 -> 71 -> 72 -> 73 -> 74 -> 75 -> 76 -> 77 -> 78 -> 79`

## Selected-run efficiency continuation — Tickets 85–89

Tickets 85–89 address the measured production-shaped selected-configuration
path after Tickets 69–84. The motivating 93,000-bar run completed in roughly
641 seconds, reached approximately 5.55 GiB peak working set, and produced a
257,665,896-byte canonical result dominated by repeated regime evidence. The
existing synthetic compiled benchmark remains useful for its narrow kernel but
does not qualify end-to-end Studio execution.

These tickets must preserve canonical accounting, evidence identity, hard
gates, deterministic reuse, durable cancellation/restart behavior, and the one
heavy-job admission boundary. They optimize existing work; they do not add a
new strategy, scheduler, store, or user workflow. The measured 93,000-bar run is
only a reproducible regression point: every solution must apply to arbitrary
backend-admissible strict replay ranges, including short and multi-year ranges,
without duration-specific branches.

### Ticket sequence and blocking frontier

- [Ticket 85 — Remove production allocation-tracing overhead](issues/85-remove-production-allocation-tracing-overhead.md) — resolved on `codex/ticket-85-disable-worker-tracemalloc` (`9e567d9f`); normal process workers leave allocation tracing disabled, with explicit diagnostic-mode telemetry and a bounded 93,000-bar 7.00× speedup comparison.
- [Ticket 86 — Preserve end-to-end research phase timings](issues/86-preserve-end-to-end-research-phase-timings.md) — resolved on `codex/ticket-86-research-phase-timings`; commit SHA recorded in the ticket Answer.
- [Ticket 87 — Contract regime evidence before object expansion](issues/87-contract-regime-evidence-before-object-expansion.md) — resolved on `codex/ticket-87-contract-regime-evidence` (`36612ba`, `51eec50`, `246759d`); source-side event/interval and chunked-indicator evidence preserves exact meaning while reducing the measured raw 93,000-bar regimes artifact by 88.69%, with legacy identity-bound readability retained.
- [Ticket 88 — Build research artifacts section-first](issues/88-build-research-artifacts-section-first.md) — resolved; blocked by 86 and 87 at planning time.
- [Ticket 89 — Optimize the small-order compiled execution adapter](issues/89-optimize-small-order-compiled-execution-adapter.md) — resolved; conditional profiling decision recorded in its Answer.

Work the primary frontier in this order:

`85 -> 86 -> 87 -> 88`

Evaluate Ticket 89 from Ticket 86's durable phase evidence after the primary
sequence. Close it `wontfix` with the measured result if the adapter does not
meet its declared threshold.

## Principal architecture review follow-up — Tickets 82–84

The 2026-09-05 review checked the current checkout and the merged Ticket 80–81
state on `codex/regime-aware-research-studio-migration`. It found three remaining
P1 boundaries that are not covered by open Tickets 58–61:

- [Ticket 82 — Bind reusable research evidence to source and execution identity](issues/82-bind-research-evidence-to-source-and-execution-identity.md) — resolved; invalidates weak package-version cache identity and protects evidence composition/handoff.
- [Ticket 83 — Preserve search failures and project admissibility consistently](issues/83-preserve-search-failures-and-project-admissibility-consistently.md) — resolved; makes serial failure sealing and Results eligibility use one fail-closed decision.
- [Ticket 84 — Enforce one heavy research job across Studio](issues/84-enforce-one-heavy-research-job-across-studio.md) — resolved; adds the accepted shared workstation capacity admission boundary.

Ticket 58 was tightened in place to cover project-scoped selected-result caching
and the complete Results port capability guard. This avoids a duplicate frontend
ticket. The audit's then-current dependency sketch was `82 || 83 || 84`, then
`58 || 59`, then `60`, then `61`; Ticket 59 required both 82 and 83 before it
composed authoritative audit/gate evidence. Current acceptance tracking records
Tickets 112 and 113 as resolved and integrated. Ticket 58's separate dependency
for Ticket 60 is satisfied. The current status snapshot below governs.

The dependency graph permits Tickets 69, 71, and 72 to begin independently, but
serial execution avoids integration conflicts and keeps the main agent's
semantic review focused. Each ticket declares its feature branch, required
commit, acceptance criteria, focused verification, non-goals, and completion
report. Start a fresh task/context for each ticket and invoke the `implement`
workflow with the complete ticket path.

### Historical branch and merge policy for Tickets 52–67

Tickets 52–67 used `codex/regime-aware-research-studio-migration` as their
integration branch. That branch is closed; this historical record does not
govern current ticket work.

### Current branch and worktree policy

`main` is the canonical baseline and representative branch for the system. For
each ticket, create one dedicated `codex/ticket-NN-*` feature branch and
worktree from the current `main` tip after all blockers are resolved. Keep
implementation off `main`; after focused verification and review, merge the
feature branch back into `main`. Do not use the closed integration branch as a
base or merge target. Ensure the selected issue Markdown is present in the
feature worktree when it is untracked at the main tip, and preserve unrelated
user changes.

## Canonical replay/accounting verification follow-up — Tickets 119–128

The external canonical replay review was independently checked against local
`main` at `399fbf9a5879e25309c69c2be486e634ff4f76e0`. Ticket 100 fixed causal
seed eligibility and the latency-transform OHLC defect. Its AC3 execution
identity now binds the owner-selected D1 engine-conservative policy and
T119/T127/T128 semantics version. The separate AC7 controlled economic-impact
comparison remains pending owner approval for the CR-08 campaign.

### Ticket sequence and blockers

- [Ticket 119 — Prevent global exits from overselling Spot holdings](issues/119-prevent-spot-exit-oversells.md) — resolved under owner-selected Option A (exit priority); Ticket 123 unblocked reservation restoration.
- [Ticket 120 — Reject short bootstrap configuration for Spot](issues/120-reject-short-spot-bootstrap.md) — resolved; Spot SHORT bootstrap is rejected while Spot LONG and Futures behavior remain covered.
- [Ticket 121 — Deliver optimistic resting-order fills to the next strategy decision](issues/121-deliver-optimistic-resting-fills.md) — resolved; optimistic fills reach the next decision exactly once, including final-bar `on_finish`.
- [Ticket 122 — Pair cumulative partial grid fills](issues/122-pair-cumulative-partial-grid-fills.md) — resolved; cumulative partial BUY quantity is paired without duplicate fills.
- [Ticket 123 — Release reservations for partially filled orders](issues/123-release-partial-order-reservations.md) — resolved; partial reservations resize before the next decision and unblocked Ticket 119.
- [Ticket 124 — Reject invalid OHLC at the engine input boundary](issues/124-reject-invalid-ohlc-engine-input.md) — resolved; invalid candle ordering is rejected before preparation/bootstrap.
- [Ticket 125 — Describe `take_profit_frac` as a global exit](issues/125-correct-global-take-profit-description.md) — resolved; catalogue declaration and focused assertion corrected.
- [Ticket 126 — Correct market-order reference-price documentation](issues/126-correct-market-order-reference-docstring.md) — resolved; immediate market actions are documented at decision-candle close plus slippage.
- [Ticket 127 — Price gap-through STOP fills from open](issues/127-price-gap-through-stop-fills-from-open.md) — resolved under the owner-selected gap-open reference policy; D1 semantics versioning is recorded under Ticket 100, alongside directional gap pricing, adverse slippage, exact reference/compiled parity, and kernel v4.
- [Ticket 128 — Quantize Spot reduce-only quantities to venue steps](issues/128-quantize-spot-reduce-only-quantities-to-venue-steps.md) — resolved under floor-and-visible-residual policy; Ticket 119 unblocked this work.

Tickets 119–128 are implemented and have focused verification recorded in
their issue Answers. The owner-selected D1 engine-conservative defaults remain
distinct from strict canonical candle assumptions. Ticket 100 AC7 remains
unchecked and ready for human review pending approval of the CR-08 economic
impact campaign; no locked-holdout access is part of this status update.

## Candidate selection evidence follow-up — 2026-12-05

- [Ticket 133 — Bind Ticket 17 gates to rolling test evidence](issues/133-bind-ticket17-gates-to-rolling-test-evidence.md) — resolved; candidate gates consume independently executed rolling development test folds with explicit day coverage. Ticket 134 is now unblocked; Ticket 135 remains a separate policy decision.

## Copilot panel review remediation (2026-12-05)

Reserved Tickets 129–131 after checking both repositories' issue files, linked worktrees, local/remote branch tips, and map/handoff reservations. The highest genuine occupied/reserved number was 128.

Numbering correction: 129, 130, and 131 supersede the erroneous provisional allocations 203, 204, and 205 respectively. The earlier inventory mistakenly matched the `202` prefix of `2026` dates as a ticket number. Use only 129–131 in implementation handoffs and branch names; 203–205 are not active reservations.

| Ticket | Status | Blocked by | Deliverable |
| --- | --- | --- | --- |
| [129](issues/129-bind-real-panel-evidence-to-candidate-decisions.md) | resolved | None | Satisfiable real-artifact candidate binding (F1) |
| [130](issues/130-bound-panel-job-failure-recovery.md) | resolved | None | Bounded durable failure/retry behavior (F2) |
| [131](issues/131-disclose-final-development-day-gaps.md) | resolved | None | Consistent final-day gap facts (F3) |

Implement 129 first; serialize overlapping app.py changes with 130. These are scheduling constraints, not domain dependencies. Main agent owns identity decisions and final validation; Luna workers receive bounded ownership.


## Binance Spot Testnet strategy integration — Ticket 164

Reserved 164 after a read-only inventory of both repositories' issue files, maps, refs and 71 linked worktrees; highest occupied or reserved number was 163. Ticket 164 starts from the explicitly authorized Ticket 108 feature revision `8f63c6aecdf29522578ea772313dffefae9b4edf`; it does not merge the inherited Paper work into `main` or accept Ticket 108.

- [Ticket 164 — Binance Spot Testnet strategy execution, accounting, and recovery](issues/164-binance-spot-testnet-strategy-execution.md) — claimed; M0/M1/M2 passed, including one actual ETHUSDT M2 fill and final authenticated STOP reconciliation. M3 capital/order/fill/STOP/recovery changes and selected recorded-input validation pass locally. The prior 2026-12-10 attempt reached canonical planning and refused economics for its then-current configuration. The later single 15/50 ETHUSDT preview stopped earlier at `CONNECT_FAILED` before account reconciliation or canonical evaluation; those 15/50 economics remain not evaluated. No M3 database, preview digest, START, or strategy order was created. Diagnose Testnet WebSocket connectivity without an order action; any further preview requires a later authorization. The historical depth-bridge and `STALE_MARKET_EVENT` causes remain unknown. Key rotation stays deferred under the user's instruction. Full prompt: [implementation brief](briefs/ticket-164-binance-spot-testnet-implementation-brief.md). Evidence: [execution report](../../analysis-reports/testnet/ticket-164-execution-report.md), [latest connector blocker](../../analysis-reports/testnet/ticket-164-m3-preview-connect-failed-20261210.json), [2026-12-10 economic blocker](../../analysis-reports/testnet/ticket-164-m3-readiness-blocker-20261210.json), and [2026-12-09 blocker](../../analysis-reports/testnet/ticket-164-m3-readiness-blocker-20261209.json).
