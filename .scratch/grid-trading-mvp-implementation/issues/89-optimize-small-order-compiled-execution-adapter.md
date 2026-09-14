# 89 — Optimize the small-order compiled execution adapter

**What to build:** If durable phase diagnostics show that the compiled
resting-order adapter still consumes at least ten percent of a representative
selected-configuration run after the earlier efficiency work, remove its
per-bar conversion overhead or deterministically select the faster canonical
matcher for small order books.

**Blocked by:** Ticket 86 — Preserve end-to-end research phase timings. This
ticket is conditional and must be closed `wontfix` with recorded evidence if the
ten-percent threshold is not met after Tickets 85–88.

**Status:** resolved

- [x] Matcher behavior and selection are independent of calendar duration and
      work for every backend-admissible replay range.
- [x] Profiling first measures order-object conversion, buffer allocation, and
      matcher execution separately on a production-shaped regime-aware run.
- [x] Implementation proceeds only when the compiled adapter accounts for at
      least ten percent of total selected-run wall time after prerequisite work.
- [x] The chosen path reuses bounded buffers or deterministically selects the
      faster canonical matcher without bypassing accounting or safety behavior.
- [x] Matcher selection and implementation identity are deterministic and
      visible in execution provenance.
- [x] Reference and compiled paths retain identical economic fingerprints over
      the established fill, fee, partial-fill, cancellation, and terminal
      disposal parity matrix.
- [x] The production-shaped fixture improves engine replay by at least 20
      percent without regressing large-order-book or Ticket 77 qualification
      workloads.
- [x] Verification uses bounded fixtures only; no archive download, full staged
      search, or historical complete matrix is required.

## Answer

Implemented on the isolated feature branch
`codex/ticket-89-small-order-compiled-adapter`, starting from
`codex/regime-aware-research-studio-migration` at
`73622f467d2453d1c22079d1c9c19f20daf281bf`.

Threshold decision and measurements:

- The Ticket 86 recorder-backed, production-shaped 93,000-bar selected run
  measured the pre-change compiled adapter at `1.143115s` out of
  `4.212204s` selected-run wall time: `27.14%`. The conditional ten-percent
  threshold was therefore met before implementation.
- The same bounded profile measured selected-run wall time at
  `4.212204s -> 1.146332s` (`72.79%` lower) and engine replay at
  `2.050304s -> 1.115832s` (`45.58%` lower). Timings are diagnostic-only and
  are not included in execution or evidence identity.
- The post-change adapter diagnostics recorded zero order conversion,
  allocation, or result-projection time for the small-book path, 93,000
  deterministic canonical-reference matcher calls, `0` compiled-kernel calls,
  and `0.386646s` matcher execution time. The latest bounded probe's reference
  and compiled economic fingerprints both equal
  `sha256:975201437d96ffe0218b4f4dae359f5c0fd7b17ecaccb10059d60c9c40e7589b`.

Implementation and parity:

- Small books (at most four resting orders) deterministically use the canonical
  reference matcher, including the per-call fill and slippage settings. Larger
  books use the Numba matcher with bounded reusable order, sorting, match, and
  projection buffers; kernel compilation is lazy so small books avoid cold
  startup.
- Accounting, reservations, constraints, strategy decisions, safety, regime
  transitions, and terminal disposal remain in the canonical Python engine.
  Matcher selection is visible through `matcher_strategy`, the versioned
  feature matrix, and implementation identity in execution provenance.
- The established Ticket 77 parity suite and the new short/representative/long
  Ticket 89 fixtures pass without economic, accounting, or large-book
  regression.

Exact focused verification:

- `gridlab/tests/test_ticket77_compiled_kernel.py` plus
  `gridlab/tests/test_ticket89_compiled_adapter.py`: **15 passed**.
- Ticket 86 identity/timing retention test: **1 passed**.
- Focused Ruff check over all changed Python files: **passed**.
- Focused `compileall` over all changed Python files: **passed**.
- The full Ticket 86 timing module was not cleanly runnable because Windows
  ACLs reject pytest temporary-directory setup/cleanup; its recorder-overhead
  check passed (`0.04%` on the bounded rerun), while two tests reported that
  environment error. Focused parity and adapter tests were run separately.
- Focused mypy remains blocked by six pre-existing optional-type errors in
  unchanged engine paths (`engine.py` lines 325, 344–345, 375, 377, and 603).
  No new error was reported in `compiled.py`.
- No archive download, historical matrix, full staged search, capacity trial,
  browser suite, or complete baseline gate was run.

Changed files:

- `gridlab/src/gridlab/engine/compiled.py`
- `gridlab/src/gridlab/engine/engine.py`
- `gridlab-studio/backend/research_timing.py`
- `gridlab-studio/backend/gridlab_runs.py`
- `gridlab/tests/test_ticket89_compiled_adapter.py`
- this ticket file

Implementation commit SHA: `4c8bf30ad81f6efabfe0eb4d7f847a37fee90c6a`.

Integration readiness: ready for review and merge into
`codex/regime-aware-research-studio-migration`; not merged here.

## Implementation contract

- Feature branch: `codex/ticket-89-small-order-compiled-adapter`
- Commit message: `perf(engine): optimize small-order execution adapter`
- Do not broaden the compiled kernel beyond parity-proven behavior.
