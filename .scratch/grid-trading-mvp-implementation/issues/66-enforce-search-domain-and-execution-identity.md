# 66 — Enforce search-domain and executed-identity semantics

**What to build:** Make every parameter-domain field meaningful and
backend-authoritative, generate one reproducible bounded family, and prove that
each executed trial is exactly the configuration that was planned.

**Blocked by:** 65 — Restore benchmark economic comparability and cache identity.

**Status:** resolved (2026-08-29)

## Why this ticket exists

Ticket 56 currently accepts `unit` and `mapping` values without applying or
validating their semantics. The seed changes identity but does not change the
deterministic family, the optimistic project revision contaminates request cache
identity, nested configuration data can be mutated through shallow copying, an
injected archive root is ignored, and the worker records—but does not enforce—the
executed effective configuration identity.

The UI must not advertise controls that have no effect, and completed evidence
must never be sealed under a planned identity it did not execute.

## Required behaviour

- Treat the backend catalogue as authoritative for parameter type, unit, legal
  values/range, activation, scale, resolution, and supported mappings.
- The browser chooses only backend-declared options. It cannot replace a
  catalogue unit with arbitrary text.
- Implement only mappings that have a precise declared transformation and
  validation contract. Hide or reject unsupported mappings rather than carrying
  inert identity metadata.
- Decide and document the deterministic-family policy:
  - if bounded enumeration is lexicographic, omit seed from that mode's UI and
    economic/cache identity; or
  - if seeded bounded selection is supported, use the seed deterministically and
    prove it changes the selected prefix without changing the legal domain.
- Keep optimistic `expected_revision` exclusively for concurrency admission. It
  must not affect search-family, request, or cache identity.
- Generate every trial from a deep immutable copy of the saved effective
  configuration. Generating one point must not mutate the project record or any
  sibling point.
- Use the explicitly supplied backend repository/archive boundary consistently
  during planning, restart, and execution. Dependency injection used by tests or
  an alternate local archive must not silently fall back to a global repository.
- Before sealing a trial as completed, compare the canonical engine's executed
  effective configuration identity with the planned trial identity. A mismatch
  is an identity failure, remains preserved as evidence, makes the family
  incomplete, and prevents winner eligibility.
- Same economic inputs and deterministic procedure reuse the same completed job
  after project revision changes; materially different domains, configuration,
  data, benchmark, engine, or build create a different identity.
- Unknown, inactive, duplicate, conflicting, non-finite, out-of-range, or
  unsupported domain definitions fail before expensive execution with exact
  backend reasons.

## Acceptance criteria

- [x] Every displayed domain control is backend-declared and affects either
      generation or explicit validation; no inert unit/mapping/seed input remains.
- [x] Project revision changes alone do not change family/request/cache identity.
- [x] The selected deterministic policy produces the same family for identical
      inputs and a predictably different family when its meaningful inputs change.
- [x] Trial generation does not mutate the saved configuration or sibling trials.
- [x] Planning and execution use the same injected archive/repository identity.
- [x] Planned-versus-executed identity mismatch fails closed and prevents family
      completion and winner eligibility.
- [x] Selected-configuration mode proves its single executed identity equals the
      bound configuration identity.
- [x] Two materially different valid configurations produce materially different
      canonical economic evidence after configuration-hash echoes are removed.
- [x] Focused frontend tests prove unsupported controls are hidden or disabled
      with an explanation.

## Required verification

- Add table-driven tests for every supported domain type, scale, resolution,
  mapping, unit, activation dependency, and rejection category.
- Add identity tests varying revision separately from every economic input.
- Add immutability tests that generate multiple nested configuration points and
  inspect the original and siblings afterward.
- Add an injected-repository test proving the worker reads the intended archive.
- Add a forced engine-identity mismatch test and prove the job cannot seal as
  complete or winner-eligible.
- Execute a bounded two-point real-engine family whose materially different
  configurations produce materially different evidence. Report the compared
  metrics and strip identity/configuration echoes before asserting difference.

## Non-goals

- Do not introduce Bayesian optimization, unbounded random search, or browser-
  side optimization.
- Do not rank candidates or open the promotion holdout.
- Do not make arbitrary user-written transformation expressions executable.

## Agent, Git identity, branch, commit, and merge

GPT-5.6 Luna may implement the bounded code and test changes. The main agent is
responsible for the domain semantics, identity/provenance decision, full diff
review, and acceptance.

Use only `usam.sersultanov@gmail.com` for every Git author and committer identity.
Before committing, verify both `git var GIT_AUTHOR_IDENT` and `git var
GIT_COMMITTER_IDENT`. Never use a corporate email and never bypass the hook.

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets
  64 and 65 merged
- Feature branch: `codex/ticket-66-search-domain-identity`
- Required commit message: `fix(research): enforce search execution identity`

Implement only Ticket 66, preserve unrelated changes and archive data, and merge
with `--no-ff` only after main-agent review.

## Completion report

Append an evidence-backed `## Answer` and report `COMPLETE` or `BLOCKED`, branch,
commit SHA, merge status, exact tests, real evidence comparison, warnings, and
remaining risks. If merged, Ticket 67 is next.

## Answer

Implemented on `codex/ticket-66-search-domain-identity` from
`codex/regime-aware-research-studio-migration`; Tickets 64 and 65 are present
in the integration ancestry, and the integration branch was not merged here.

The backend catalogue now declares each searchable field's type, unit, legal
range, scale, resolution, mapping, and nullability. Search admission validates
those declarations, canonicalizes supported action sets, rejects unsupported or
conflicting domains before execution, and deep-copies every generated trial.
The deterministic policy is
`lexicographic_bounded_enumeration/v1`; seed is omitted from the V2 UI and
family/request/cache identities, while expected revision remains admission-only.
Normalized domains define request identity, so equivalent backend-declared
encodings share cache identity.

The worker now uses an explicitly supplied archive root for browser data,
panel data, and execution, verifies each canonical engine effective identity
against its planned trial identity, preserves mismatched evidence as a failed
trial, and prevents family completion or winner eligibility. Completed cache
reuse is limited to fully completed winner-eligible families. The V2 UI renders
only backend-declared domain controls and no longer exposes arbitrary unit,
mapping, or inert seed inputs. Typed V2 OpenAPI contracts were updated.

Evidence:

- `.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket66_search_domain_identity.py gridlab-studio/tests/test_ticket56_parameter_search.py gridlab-studio/tests/test_ticket64_research_job_lifecycle.py gridlab-studio/tests/test_ticket65_benchmark_comparability.py -q` — 80 passed.
- `.\.venv\Scripts\ruff.exe check` over all changed backend/test Python files — passed.
- V2 `pnpm run typecheck` — passed; V2 `pnpm run test` — 47 tests passed across 9 files. The frontend runner required elevated process creation because sandboxed Vite initially returned Windows `spawn EPERM`.
- The bounded canonical engine family used identical synthetic candles and
  valid `grid.levels` points 8 and 24. After stripping identity/configuration
  echoes, outputs were:

  `8 → final_equity=260.2580757932178, fees_paid=0.6952752881700001, realized_pnl=9.470850236610012, n_trades=7.0`

  `24 → final_equity=251.40944326756846, fees_paid=0.5275933555201073, realized_pnl=-1.1968997336328662, n_trades=5.0`

Warnings are limited to existing Pydantic schema-shadowing, FastAPI/Starlette
deprecations, and the host's permission-denied temporary directories; archive
data and unrelated working-tree changes were preserved. No complete historical
baseline gate or browser end-to-end run was requested or run. The economic
sensitivity evidence is a bounded canonical-engine replay, not a profitability
claim or promotion evidence.

Ready for main-agent review and `--no-ff` merge. Ticket 67 remains next after
integration.

## Merge update — 2026-08-29

Merged into `codex/regime-aware-research-studio-migration` by fast-forward at
`aec38e148d5ba4d69a6823b87a37d393c1117274`. The user later declined Ticket 67
as a separate qualification effort; the remaining narrow cross-ticket cleanup
is recorded under reopened Ticket 56.
