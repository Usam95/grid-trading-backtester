# 77 — Add a parity-proven compiled GridLab kernel

**What to build:** Provide a compiled execution path for supported canonical
regime-aware replays while retaining the Python engine as the readable reference
and proving that both paths produce equivalent accounting, decisions, safety
postures, and result evidence.

**Blocked by:** 69 — Evaluate regime transitions in linear time; 70 — Compact
repeated transition-posture evidence.

**Status:** ready-for-agent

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

- [ ] Golden and randomized differential tests prove reference/compiled parity
      for every supported semantic dimension.
- [ ] Adversarial tests cover gaps, extreme prices, partial fills, fee assets,
      insufficient holdings, transition boundaries, late fills, and terminal
      states.
- [ ] Unsupported configurations are explicitly rejected or routed to the
      reference engine with a visible reason.
- [ ] Result identities distinguish kernel/build changes while equal supported
      executions retain equivalent economic fingerprints.
- [ ] A 93,000-bar warm replay targets under 10 seconds on the declared
      qualification workstation.
- [ ] A 525,600-bar warm replay targets under 30 seconds on that workstation;
      unmet targets remain reported evidence rather than weakened tests.
- [ ] Memory use remains bounded and is reported for both workloads.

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

Use the required personal Git identity. Append an evidence-backed `## Answer`
with supported feature matrix, parity corpus results, cold/warm timings, memory,
tests, commit SHA, merge state, warnings, and remaining risks.
