# 16 — Produce rolling, expanding, return and activity evidence

## Ticket 118 calendar supersession

For new evidence in the restarted campaign, Ticket 118 supersedes the historical
24-month/eight-fold geometry below: use 22 initial training months, four
non-overlapping 3-month test folds, 34 development months, and a 10-month
reserved interval in a 44-month source window. This does not rewrite or relabel
any prior artifact or Answer. Quarterly gate-count semantics are retained and
must be interpreted against four tests.

**What to build:** Evaluate one declared strategy family through the accepted chronological rolling and expanding development paths, producing flow-adjusted returns, drawdowns, completed-cycle breadth, state-reset proof, and transparent per-fold and linked pass/fail evidence.

**Blocked by:** 15 — Run a resumable adaptive research job and visualize its epochs.

**Status:** resolved

- [x] Eight rolling folds use 24 training months followed by three unseen test months over the accepted development range.
- [x] Expanding sensitivity uses the same eight test boundaries and never influences the primary rolling selection path.
- [x] No open order, inventory lot, high-water mark, realized result, or other trading state crosses a fold boundary.
- [x] No adaptation classifier, confirmation, residence, cooldown, epoch, or transition state crosses a fold boundary; each fold warms up only from its eligible past evidence.
- [x] Quarterly positivity, median return, linked annualized return, drawdown, and completed-cycle requirements are calculated on the common flow-adjusted allocation denominator.
- [x] Cycle counts use finalized cumulative paired obligations and report attributable native-asset fees.
- [x] Every fold exposes exact training/test dates, candidate/configuration identity, resets, results, and gate reasons.
- [x] Random cross-validation and outcome-aware interval removal are impossible through the accepted interface.

## Answer

Implemented on `codex/ticket-16-walk-forward-evidence`. The strict evidence endpoint
uses eight fixed chronological 24-month/3-month folds, keeps expanding sensitivity
separate from rolling selection, fails closed on missing months, seals the following
12-month holdout, emits reset/identity/gate/cycle evidence, and calculates returns,
drawdown, positivity, median, linked annualization, and cycle breadth on the common
`250 USDT` allocation denominator, with explicit rolling/expanding quantitative gate
results and fail-closed provenance. The typed API contract is exported for the Studio.
