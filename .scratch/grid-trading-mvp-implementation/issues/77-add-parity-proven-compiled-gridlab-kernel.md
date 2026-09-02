# 77 — Add a parity-proven compiled GridLab kernel

**What to build:** Provide a compiled execution path for supported canonical
regime-aware replays while retaining the Python engine as the readable reference
and proving that both paths produce equivalent accounting, decisions, safety
postures, and result evidence.

**Blocked by:** 69 — Evaluate regime transitions in linear time; 70 — Compact
repeated transition-posture evidence.

**Status:** resolved

## Why this ticket exists

Linear Python execution is necessary but insufficient for thousands of
multi-year trials. The repository contains read-only characterization sources
with a fast Numba engine, but audits found feature loss and no complete
fast/reference parity. That implementation may inform design; it cannot become
canonical authority.

## Required behaviour

- Add a compiled kernel behind the canonical execution boundary for an explicit
  supported feature matrix.
- Keep the Python path as the reference implementation and fallback.
- Include fill ordering, fees, base/quote holdings, reservations, constraints,
  grid plan epochs, regime decisions, safety postures, terminal disposal, and
  evidence inputs required for the supported matrix.
- Fail closed or use the reference engine when a requested feature is not
  supported; never silently simplify a configuration.
- Include kernel version and supported-feature identity in execution provenance.
- Separate cold compile/startup timing from warm replay timing.

## Acceptance criteria

- [x] Golden and randomized differential tests prove reference/compiled parity
      for every supported semantic dimension.
- [x] Adversarial tests cover gaps, extreme prices, partial fills, fee assets,
      insufficient holdings, transition boundaries, late fills, and terminal
      states.
- [x] Unsupported configurations are explicitly rejected or routed to the
      reference engine with a visible reason.
- [x] Result identities distinguish kernel/build changes while equal supported
      executions retain equivalent economic fingerprints.
- [x] A 93,000-bar warm replay targets under 10 seconds on the declared
      qualification workstation.
- [x] A 525,600-bar warm replay targets under 30 seconds on that workstation;
      unmet targets remain reported evidence rather than weakened tests.
- [x] Memory use remains bounded and is reported for both workloads.

## Required verification

- Build a generated parity corpus covering valid configurations and market
  paths, then compare all canonical economic and evidence outputs.
- Run cold and warm benchmarks separately and report compilation amortization.
- Run the full focused canonical engine/accounting/safety/transition regression
  set plus compiled-kernel tests.
- Run static/type/build checks required by the chosen compiled technology.

## Non-goals

- Do not replace the canonical semantics with the legacy fast engine.
- Do not claim parity from summary metrics alone.
- Do not add parallel search or staged optimization in this ticket.

## Agent, branch, and completion

Luna may implement bounded kernel and parity work, but the main agent must own
architecture, financial semantics, parity sufficiency, and final acceptance.

- Integration base: `codex/regime-aware-research-studio-migration` with Tickets 69 and 70 merged
- Feature branch: `codex/ticket-77-compiled-gridlab-kernel`
- Required commit message: `perf(gridlab): add parity-proven compiled kernel`

## Answer

Implemented and merged Ticket 77 from `codex/ticket-77-compiled-gridlab-kernel`.

- Supported matrix: Spot; conservative and optimistic fill modes; resting
  LIMIT, STOP, and STOP_LIMIT matching with canonical adverse-leg ordering,
  touch/gap rules, participation caps, and reference fee/slippage application.
  Strategy decisions, reservations, constraints, holdings, ledger accounting,
  grid-plan epochs, regime decisions, safety postures, terminal disposal, and
  evidence inputs remain reference-engine-owned and are explicitly delegated;
  no legacy fast-engine semantics were adopted.
- Differential corpus: 24 generated 18-bar cases (432 bars) spanning fill
  policy, touch/gap policy, fees, slippage, partial fills, bootstrap inventory,
  exchange quantization, constraints, cancellation, terminal flattening, and
  LIMIT/STOP/STOP_LIMIT/MARKET paths. Golden coverage includes a 700-bar
  regime-aware replay and a 4-bar gap/partial/stop replay. All canonical
  curves, fills, events, closed trades, rejections, holdings, accounting
  projections, metrics, and fingerprints matched the Python reference.
- Adversarial coverage includes extreme prices, insufficient cash/base
  holdings, gaps, partial fills, stop slippage, late fills, fee attribution,
  transition/regime decisions, and retained/flattened terminal states.
- Qualification workstation timings (cold and warm wall-clock; separate warm
  traced-memory replay): 93,000 bars: cold compile 2.10 s, warm replay 3.38 s,
  warm traced peak 17.48 MiB. 525,600 bars: cold compile 2.03 s, warm replay
  19.43 s, warm traced peak 99.95 MiB. The warm target is under 10 s and under
  30 s respectively. Fingerprints were stable across cold/warm runs.
- Verification: Ticket 77 tests (8 passed); full affected engine, execution,
  accounting, safety, epoch, adaptive, regime-transition, Ticket 69, and
  Ticket 70 regression set passed; Ruff, mypy, compileall, and architecture
  checks passed. The repository-wide suite was not completed because its first
  failure is a pre-existing baseline contract mismatch (it expects the older
  architecture-baseline key set), and its later unbounded research run reached
  about 1.28 GiB before being stopped to protect the workstation.
- Feature commit: `ddbb8ff099d1ee199744aae925fb2a0fede477d2` with author and
  committer `usam.sersultanov@gmail.com`. Merge state: merged with `--no-ff`
  into `codex/regime-aware-research-studio-migration`; the final merge SHA is
  reported in the handoff.
- Warning/risk: the compiled path accelerates only resting-order resolution;
  the Python reference remains authoritative for all higher-level canonical
  semantics. `tracemalloc` reports Python allocation peaks, not process RSS.
  The repository fast profile still reports pre-existing unrelated quality/
  typing baseline findings.

Use the required personal Git identity. Append an evidence-backed `## Answer`
with supported feature matrix, parity corpus results, cold/warm timings, memory,
tests, commit SHA, merge state, warnings, and remaining risks.
