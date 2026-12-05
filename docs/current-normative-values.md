# Current normative values

Status: authoritative catalogue for the Ticket 01 baseline  
Effective: 2026-07-19  
Authority: comprehensive specification plus its linked accepted decision records

Only values in the **Current value** column are effective. The final section is
visibly non-normative and exists to prevent retained decision history from being
implemented accidentally. Where this catalogue is less strict than an accepted
decision record, that record controls until both are reconciled explicitly.

## Capital, sizing, orders, and loss

| Quantity | Current value | Normative source |
| --- | --- | --- |
| First-live grid capital envelope | **≤ 250 USDT** equivalent, immutable per run | comprehensive spec §3 |
| Principal with minimum reserve | **≤ 245 USDT** | comprehensive spec §3 |
| Fee reserve | greater of **5 USDT** or **2× projected fees** for obligations plus bounded terminal disposal | comprehensive spec §3 |
| Exposure-increasing buy principal | **≤ 20 USDT**, quantized | comprehensive spec §3 |
| Fixed quote principal search domain | **10–20 USDT** | validation decision record |
| Effective managed grid orders | **≤ 20**, one per rung | comprehensive spec §3 |
| Configured rung-count search domain | integer **5–21**; a 21st rung is admissible only when every reachable state remains within 20 effective orders | risk and validation decision records |
| Venue order headroom | greater of **10 slots** or **20%** of the authenticated venue limit | comprehensive spec §3 |
| Daily loss → `REDUCE_ONLY` | lesser of **2%** and **5 USDT** | comprehensive spec §3 |
| Run drawdown → `REDUCE_ONLY` | lesser of **8%** and **20 USDT** | comprehensive spec §3 |
| Terminal equity loss → global stop | lesser of **12%** and **30 USDT** | comprehensive spec §3 |
| Loss warning | **80%** of each accepted loss threshold | comprehensive spec §3 |
| Stop-price safety buffer | **2%** of initial equity | risk decision record |

## Freshness, retries, and operational deadlines

| Quantity | Current value | Normative source |
| --- | --- | --- |
| Executable valuation freshness | older than **5 s** → `FROZEN` | comprehensive spec §3 |
| Strategy-input freshness | older than **15 s** → at least `REDUCE_ONLY` | comprehensive spec §3 |
| Authenticated control-path outage | **10 s** → `FROZEN` | comprehensive spec §3 |
| Clock offset | beyond **500 ms**, or timestamp rejection → `FROZEN` | comprehensive spec §3 |
| Full authenticated reconciliation | startup and at least every **60 s**, plus named triggers | comprehensive spec §4 |
| WebSocket rotation | before **23 h**, with overlap | comprehensive spec §6 |
| External dead-man critical alert | **2 min** | risk decision record |
| Planned shutdown | warn at **30 s**; bound **60 s** | risk decision record |
| Post-only placement sequence | **3 total attempts** within **10 s**; waits **250 ms**, then **1 s** | comprehensive spec §2 |
| Post-only displacement | lesser of **0.25%** of rung price or **25%** of adjacent gap | comprehensive spec §2 |
| Terminal IOC child | ≤ remaining inventory, **50 USDT**, **10%** of fresh depth, within **1%** worst-price band | risk decision record |
| Terminal IOC sequence | **≤ 5 attempts in 30 s** | risk decision record |
| Health/metric age | **≤ 30 s** | comprehensive spec acceptance 30 |
| Journal commit p99 | **≤ 250 ms** | comprehensive spec acceptance 30 |
| Event receipt→commit p99 | **≤ 1 s** | comprehensive spec acceptance 30 |
| Dispatch-ready→attempt p99 | **≤ 1 s** | comprehensive spec acceptance 30 |
| Protected health p95 | **≤ 500 ms** | comprehensive spec acceptance 30 |

## Research and validation thresholds

Research values below distinguish the current implementation from the approved
requirement and retained historical policy. A current implementation value is
not automatically an approved promotion requirement. The comprehensive
specification is the source for approved requirements unless a later accepted
decision explicitly supersedes it.

| Quantity | Current implementation / applicability | Approved requirement | Historical policy or threshold origin |
| --- | --- | --- | --- |
| New-production source calendar | **44** complete calendar months, 2023-04-01 through 2026-11-30 UTC; **34** development months followed by **10** reserved months | Ticket 118 calendar v2 | The older **60**-month / 48-development + 12-holdout calendar remains valid for historical artifacts only (comprehensive spec acceptance 1); retain those identities and Answers. |
| Development geometry | **22** initial training months, then **4** non-overlapping rolling test folds of **3** months each | Same geometry; positive-quarter gate counts are re-expressed as **3 of 4** | Ticket 118 decision and `development-holdout-calendar/v2`; monetary, cycle, fee, execution, and risk thresholds were to remain unchanged unless separately reviewed. |
| Reserved interval | 2026-02-01 through 2026-11-30 UTC; dates have been historically exposed | Reserved historical dates may be evaluated only under an honestly labeled, separately authorized policy; they are **not an unseen holdout** | Ticket 114 exposure gate remains controlling. Do not claim unseen-holdout or promotion qualification from these dates. |
| Robustness panel | **5** research symbols; **4** required qualifiers | Proposed symbol plus at least **4 of 5** panel symbols satisfy positive rolling and expanding breadth rules | Comprehensive spec acceptance 4. The nine-symbol eligible source set in Ticket 118 is not the research panel. |
| Regime support | Proposed symbol: **60 distinct classified test days** per trend/volatility class and **20** per cell. Panel: **120 symbol-days per cell**, across at least **3 symbols** and **4 test folds**. | Same minimums; insufficient evidence remains distinct from a measured negative result | The proposed-symbol floors originate in comprehensive spec acceptance 5. Panel-day/fold floors are the Ticket 133 development-coverage contract. Count only distinct rolling-test dates; training may warm causal labels but supplies no economic results or counted coverage. |
| Positive regimes | Current evidence reports positive cells and sideways aggregate separately | At least **5 of 9** cells and positive aggregate sideways result | Comprehensive spec acceptance 5. Threshold remains **5 of 9**, not a current verdict inferred from historical Ticket 17 Answers. |
| Regime result concentration | Implemented admission gate: no single positive regime cell contributes over **70%** of positive-cell net result. Positive-symbol and positive-month shares remain diagnostics; they do not substitute for or alter the regime-cell gate. | Same | The **70%** threshold originates in comprehensive spec acceptance 5 and is implemented under Ticket 134; see [ADR 003](../docs/adr/003-ticket17-regime-cell-concentration.md). The former **35%** symbol/month admission policy is historical implementation policy, not the approved regime-cell requirement. |
| Cycle evidence | Current implementation requires **24 total** completed cycles on each rolling and expanding path across the **12 test months**. No per-fold minimum is added under the current owner decision. | Preserve the **24**-cycle total across the **12 test months**, with positive aggregate realized cycle result. Holdout requirement remains **12** cycles across at least **8 UTC months**, where applicable under a valid holdout policy. | Comprehensive spec acceptance 10 historically specified **24** cycles per path and at least **2** in **6 of 8** folds. The 6-of-8 breadth is historical policy for the former eight-fold calendar and is not mechanically rescaled to four folds. Ticket 118 required preserving cycle thresholds; the current owner decision clarifies applicability without changing the 24 total. |
| Qualification claim scope | Symbol-specific qualification is the default claim; cross-symbol generalization is optional and requires the generalization evidence track. | Both claims require own-symbol out-of-sample evidence, costs/stress, provenance, execution/accounting safety, and complete inspection/multiple-testing controls. Panel breadth is mandatory only for generalization; panel observations affecting selection are recorded in the exposure ledger. | Ticket 135 approved this distinction. A symbol-specific result does not claim generalization; current cross-symbol panel calibration is not identical frozen-candidate transfer. |
| Search budget | Fresh Search is blocked by its fail-closed capacity guard; no current qualified envelope | **512** Sobol points per spacing stratum; at most **4** plateau seeds; **51-point** neighborhoods | Comprehensive spec acceptance 6 is the historical requirement, not a current capacity qualification. Do not bypass the guard or reuse the stale envelope. |
| Deflated Sharpe Ratio confidence | Existing candidate gate | **≥ 0.95** | Comprehensive spec acceptance 7 |
| Rolling return gates | Calendar v2 uses four tests | **≥ 3/4** positive test quarters; median **≥ 0.75%**; linked annualized **≥ 5.0%** | The positive-quarter count is the Ticket 118 re-expression of acceptance 8's former **6/8**. Median and annualized thresholds retain their original source. |
| Expanding return gates | Calendar v2 uses the same four test boundaries | **≥ 3/4** positive test quarters; annualized **≥ 3.0%** | Ticket 118 re-expresses acceptance 8's former **5/8** positive quarters as **3/4**; annualized threshold retained. |
| Holdout return and fidelity | Reserved dates are exposed historical dates; no unseen-holdout status | Historical specification: minute and event holdout returns each **≥ 4.0%**; absolute return and max-drawdown differences each **≤ 1 percentage point** | Comprehensive spec acceptance 9. Applicability to the exposed reserved interval is unresolved; this is not evidence that the gate passed. |
| Paper participation | baseline **≤ 5%** of reusable observed volume; adverse **2.5%** | Same | Comprehensive spec §5 and acceptance 11 |
| Adverse queue ahead | **2×** baseline | Same | Validation decision record |

[Ticket 133](../.scratch/grid-trading-mvp-implementation/issues/133-bind-ticket17-gates-to-rolling-test-evidence.md)
binds candidate-eligible Ticket 17 gate evidence to independent rolling
test-fold executions. Ticket 134 implements the positive-regime-cell
net-result concentration gate; see [ADR 003](../docs/adr/003-ticket17-regime-cell-concentration.md).
[Ticket 135](../.scratch/grid-trading-mvp-implementation/issues/135-decide-symbol-specific-qualification-policy.md)
records the approved distinction between symbol-specific qualification and
cross-symbol generalization. Historical Answers remain records of their own
evidence and must not be rewritten into current verdicts. In particular,
Ticket 17's historical “5 of 9” result is not the current verdict for
calendar-v2 evidence.

## Qualification and promotion intervals

| Quantity | Current value | Normative source |
| --- | --- | --- |
| Production-Data Paper qualification | **30 consecutive UTC days**, extend unchanged to **90 days** only for activity | comprehensive spec acceptance 12–13 |
| Paper natural activity | **≥ 2** paired cycles and ordinary fills on **≥ 3 UTC dates** | comprehensive spec acceptance 13 |
| Paper decision-ready availability | **≥ 99.5%**; unavailable **≤ 3 h 36 min / 30 d**; no unplanned interval over **30 min** | comprehensive spec acceptance 14 and §7 |
| Paper planned recovery evidence | **≥ 3 restarts**, one with a resting order, plus named fault drills | comprehensive spec acceptance 15 |
| Testnet campaign | **13** scenario families + **7 consecutive reset-free days** | comprehensive spec acceptance 16–17 |
| Paper start freshness | no later than **30 elapsed days** after locked holdout endpoint | comprehensive spec acceptance 19 |
| Promotion evidence freshness | complete Paper and Testnet/reconciliation endpoints each **≤ 24 h** old | comprehensive spec acceptance 20 |
| Live confirmation | re-authenticate and confirm within **15 domain minutes**; single use; **2** fresh fail-closed preflights | comprehensive spec acceptance 21 |
| First-live probation | **30 days**, extend unchanged to **90 days** only for activity | comprehensive spec acceptance 23–24 |
| First-live probation activity | **≥ 1** real cumulative paired cycle and ordinary live fills on **≥ 2 UTC dates** | comprehensive spec acceptance 24 |
| Probation review cadence | daily for first **7 UTC observation days**, then at least once per **7-day** interval | comprehensive spec acceptance 23 |

## Retention, recovery, infrastructure, and cost

| Quantity | Current value | Normative source |
| --- | --- | --- |
| Local JSONL diagnostic rotation | **7 days or 500 MiB**, whichever comes first | comprehensive spec §7 |
| Collected logs and spans | **30 days** | comprehensive spec §7 |
| Low-cardinality metrics | **120 days** | comprehensive spec §7 |
| Raw diff-depth ring | **5 min**, unless a material incident seals it | comprehensive spec §8 |
| Complete authoritative evidence: journals, configurations, schemas, migrations, operator actions, accounting, reconciliation, risk, lifecycle, live venue facts, and incident history | **Life of the system** | comprehensive spec §8 |
| Exact promotion datasets and captures | **Life of the system** | comprehensive spec §8 |
| Qualifying Paper, Testnet, and first-live bundles | **Life of the system** | comprehensive spec §8 |
| Critical incidents | **Life of the system** | comprehensive spec §8 |
| Failed non-promoted Paper/Testnet evidence | **1 year** | comprehensive spec §8 |
| Warning incident bundles and non-promoted full replays | **1 year** | comprehensive spec §8 |
| Backup cadence while protected state advances | nominally every **10 min** | comprehensive spec §8 |
| Protected-state objective | **15 min RPO**; **60 min frozen RTO** | comprehensive spec §8 |
| Verified recoverable points | one per UTC day for **30 days**, plus named change points | comprehensive spec §8 |
| Restore/disaster cadence | isolated restore **weekly**; fresh-VM drill **monthly** and at named gates | comprehensive spec §8 |
| Azure VM baseline | `Standard_B1ms`, **1 vCPU / 2 GiB**, no swap, **≥ 384 MiB** available | comprehensive spec §10 and acceptance 29 |
| Capacity campaign | **24 h** representative workload | comprehensive spec acceptance 29 |
| Resize path | `B1ms` → `B2als_v2` (**2/4**) → `B2as_v2` (**2/8**) | comprehensive spec acceptance 31 |
| Managed disk | **64 GiB E6 LRS** Standard SSD | comprehensive spec §10 |
| Blob tier | new objects Hot ZRS; eligible closed evidence Cool after **30 days**; no automatic Archive | comprehensive spec §10 |
| Azure cost thresholds | warn at **EUR 35**; operator-review incident at **EUR 50** | comprehensive spec §10 |
| Branch coverage | **90%** critical packages; **80%** production overall | comprehensive spec §11 |

## Superseded values (not effective)

The following retained historical decisions are **excluded** from implementation:

| Superseded item | Effective replacement | Decision source |
| --- | --- | --- |
| Engine runtime version **1.1.0** conflicting with package/Studio **1.0.0** | root `VERSION` is authoritative; all Ticket 01 surfaces report **1.0.0** | verification/release decision 5 |
| Fixed **11** configured rungs / 11 orders | validated **5–21** rungs with **≤ 20** effective orders | risk and validation records |
| Rung domain **5–20** | amended **5–21** domain with the 21st-rung admission rule | validation record |
| Microsoft Entra OIDC operator login | source-IP-restricted non-root **SSH key** is the sole human access gate | security record |
| Key Vault credential materializer and early access variants | restricted direct Key Vault access; resolve `latest` once during frozen startup and pin exact version | security/Azure records |
| Scheduled OS updates, Livepatch, and reboot policy | accepted visible `SECURITY_MAINTENANCE_DEFERRED` exception for MVP1 | Azure record |
| Scrubber-only observability | approved fields/types plus centralized recursive redaction and canary tests | security record |
