# Verification strategy

Verification is routed by cost and evidence role. The fast pass is the edit-feedback loop; it is not release proof and it is not research-integrity proof.

## Profiles and routing

| Profile | Use for | Python selection | Additional stages |
| --- | --- | --- | --- |
| `docs` | Documentation-only changes | No Python test suite | Documentation/static checks only |
| `frontend` | Typed Studio-only changes | No unrelated Python research tests | Generated contracts, typecheck, unit tests, build; no Playwright |
| `fast` | Ordinary bounded product/engine changes | Baseline profile contracts plus canonical adaptive-grid and epoch-transition smoke tests | Static architecture/quality checks; no coverage or browser suite |
| `research-integrity` | Data identity, resampling, panel, walk-forward, adverse-execution, or production-loader changes | `pytest -m research_integrity` (with bounded file-level xdist where appropriate) | Real research-evidence and production-loader checks |
| `full` | Complete merge/release gate | Historical complete baseline command | Branch coverage, all Python tests, typed frontend verification, and Playwright |
| `auto` | Working-tree routing | Selects `docs`, `frontend`, `fast`, or `research-integrity` from changed paths | Prints the selected profile and reasons |

The historical `python tools/verify_baseline.py` command remains the complete gate. It must not be replaced by the fast selection.

The full gate runs tests marked `performance_budget` serially without coverage
instrumentation, then runs the remaining Python suite with branch coverage.
Both steps are required. The serial step keeps concurrent test work and
coverage tracing out of the elapsed-time measurements.

## Commands

Typical commands from the repository root are:

```powershell
# Bounded fast profile
.\.venv\Scripts\python.exe tools\verify.py --profile fast

# Complete research-integrity profile
.\.venv\Scripts\python.exe tools\verify.py --profile research-integrity

# Safe file-oriented parallelism for independent modules
.\.venv\Scripts\python.exe -m pytest -m research_integrity -n auto --dist loadfile

# Complete historical merge gate
python tools/verify_baseline.py
```

`--dist loadfile` keeps each test module in one worker, preserving module-scoped fixtures and avoiding duplicated expensive fixtures across workers. Do not use parallelism as a reason to weaken assertions or replace real execution.

For bounded Research Studio workflow integration and recovery checks, use the
validation-only profiles documented in
[research-e2e-validation.md](research-e2e-validation.md). Their blocked stages
are readiness evidence and must not be bypassed to make a run appear green.

## Classification and evidence meaning

`research_integrity` marks the complete Ticket 16 walk-forward, Ticket 17 panel/regime/adverse, and Ticket 46 production-panel modules. This ensures data identity, resampling, durable-job behavior, fail-closed coverage, and evidence sensitivity travel together when research semantics change. Marker selection changes scheduling only; it does not change assertions or evidence inputs.

The bounded `fast` profile is a smoke loop, not every unmarked test. During implementation, run the directly affected test module as well as `fast`; use `full` before claiming complete verification.

The marked tests are evidence checks, not profitability claims. A computed artifact means the required sections were derived from the declared execution and data inputs; it does not mean every regime cell was observed, that a gate passed, or that future trading will be profitable. Missing coverage and unobserved cells remain explicit fail-closed outcomes.

## Timing expectations

Measurements recorded on 2026-08-09 are guidance, not portable deadlines: 624 Python tests collected; Ticket 17 took about 81 seconds for 34 tests; canonical adaptive plus epoch-transition tests took about 16 seconds for 97 tests; Ticket 46 took about 369 seconds for nine tests, including one real production-loader test at about 218 seconds. Branch coverage made a representative research test about 1.8x slower (12.4 to 22.1 seconds). Reports should record profile, commands, exit codes, elapsed time, and slowest tests. Timing budgets warn and guide investigation; they are not heterogeneous-machine pass/fail assertions.

The runner uses advisory wall-clock budgets: docs 30 seconds, frontend 120 seconds, fast 90 seconds, research-integrity 600 seconds, and full 3600 seconds. Exceeding a budget prints a warning and the overrun; it does not make an otherwise correct test fail.

Post-implementation measurements on the same machine: the final fast profile ran 122 tests in 41.0 seconds end-to-end; frontend fast verification completed in 73.8 seconds; the expensive 34-test subset completed in 399.6 seconds end-to-end. The corrected full gate progressed into the coverage suite but did not complete inside a 20-minute diagnostic window, so further full/coverage optimization remains warranted.

## Interpretation rule

A green fast pass means only that the selected bounded/static checks passed. It explicitly does not establish the complete merge gate, research-integrity evidence, branch coverage, production-loader behavior, or browser behavior. Use `research-integrity` when data or evidence semantics change, and `full` before release or merge completion.
