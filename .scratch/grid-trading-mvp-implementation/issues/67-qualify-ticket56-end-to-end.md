# 67 — Qualify Ticket 56 end to end

**What to build:** Prove, through the real Research Studio V2 and shared backend,
that selected-configuration and bounded parameter-search runs are reproducible,
restart-safe, cancellable, economically identity-bound, and ready to feed the
Results workspace.

**Blocked by:** 64 — Repair durable research-job lifecycle and reviewed-plan
execution; 65 — Restore benchmark economic comparability and cache identity;
66 — Enforce search-domain and executed-identity semantics.

**Status:** wontfix (2026-08-30) — user declined a separate qualification effort.

## Why this ticket exists

The existing Ticket 55/55A/56 suites pass, but several defects survived because
the tests emphasize schemas, routes, and persistence rather than full behavioral
execution. This ticket is a qualification gate, not an opportunity to weaken
assertions or silently repair unrelated product scope.

## Required behaviour and evidence matrix

Qualify both execution modes through the same public V2/backend workflow using a
small, checksum-valid, strict-replay dataset:

1. **Selected configuration:** preview, review, start, reconnect, complete
   exactly one attempted identity-matching trial, and expose immutable evidence.
2. **Bounded search:** preview a two-or-three-point family, start the reviewed
   identity, display truthful progress, preserve every point, and seal only after
   all required points reach an honest terminal state.
3. **Cancellation:** cancel a running multi-trial family, prove that no later
   trial starts, refresh/restart, and confirm it remains cancelled and
   winner-ineligible.
4. **Restart/resume:** interrupt an eligible job at a checkpoint, restart the
   backend, reattach through V2, preserve sealed trials, and execute each pending
   trial at most once.
5. **Cache:** repeat identical completed requests after project revision changes
   and prove reuse without duplicate economic execution; vary one material
   identity dimension and prove a cache miss.
6. **Benchmark gate:** demonstrate successful admission with compatible completed
   evidence and fail-closed admission for pending, failed, ineligible, and
   incompatible evidence.
7. **Economic sensitivity:** execute two materially different regime-aware
   configurations and prove at least one declared economic/ledger output changes
   after removing identity echoes.

## Acceptance criteria

- [ ] Live OpenAPI contains every Ticket 55/56 route used by Research Studio V2.
- [ ] Both execution modes complete through the real backend with recorded job,
      family, configuration, dataset/range, benchmark, engine, build, and schema
      identities.
- [ ] Browser refresh and backend restart reattach to the same job without
      duplicate execution.
- [ ] Cancellation and partial completion remain fail-closed and cannot expose a
      winner.
- [ ] Attempted/completed/failed/planned counts match the persisted trial ledger.
- [ ] Cache hit and material cache miss behavior are demonstrated end to end.
- [ ] Benchmark acquisition and terminal-disposal accounting matches an
      independent calculation.
- [ ] Materially different configurations produce materially different evidence.
- [ ] V2 displays actionable backend errors without raw misleading `Not Found`
      messages or browser-side financial recomputation.
- [ ] No inaccessible archive partition is deleted, silently skipped, or replaced
      to make qualification pass; any remaining environmental limitation is
      isolated and reported.
- [ ] The ticket records whether Ticket 57 is `READY` or `BLOCKED`, with exact
      reasons.

## Required verification

- Run the focused backend Ticket 55/55A/56/64/65/66 suites once on the unchanged
  final tree.
- Run Research Studio V2 typecheck, affected unit tests, production build, and
  focused Playwright real-backend workflow tests.
- Run the situation-aware verifier if proportionate to the touched paths.
- Do not run or claim the historical complete baseline gate unless the user
  explicitly requests complete/merge-ready verification.
- Save a concise qualification artifact containing commands, versions, job IDs,
  identities, transitions, trial counts, elapsed times, compared economic
  outputs, fixture/reduced/full-scale classification, and remaining warnings.

## Change policy

This is primarily a verification ticket. Small defects directly preventing the
matrix may be fixed with focused regression tests. If qualification reveals a
new financial-semantic, identity, or architectural defect, stop, leave Ticket 67
open, and create a separate agent-ready issue rather than hiding the expansion.

## Non-goals

- Do not build the Ticket 57 Results workspace.
- Do not rank or promote a candidate.
- Do not expand into Operations, Paper, Testnet, or live authority.
- Do not run an expensive full production search merely to demonstrate plumbing.

## Agent, Git identity, branch, commit, and merge

GPT-5.6 Luna may run the bounded qualification and mechanical fixes. The main
agent owns the final integrity assessment and the decision to unblock Ticket 57.

Use only `usam.sersultanov@gmail.com` for every Git operation. Before any commit,
verify `git var GIT_AUTHOR_IDENT` and `git var GIT_COMMITTER_IDENT` both report
that exact email. Never use a corporate address and never bypass the hook.

- Integration base: `codex/regime-aware-research-studio-migration`, with Tickets
  64–66 merged
- Feature branch: `codex/ticket-67-ticket56-qualification`
- Required commit message: `test(research): qualify ticket 56 end to end`

Commit only qualification-owned tests, artifacts, ticket updates, and any small
directly required regression fix. Merge with `--no-ff` only after main-agent
review.

## Completion report

Append a complete evidence-backed `## Answer`. Report `COMPLETE` or `BLOCKED`,
branch, commit SHA, merge status, exact commands and results, real job IDs,
identity evidence, warnings, unresolved risks, and the explicit Ticket 57
readiness decision.

## Answer

Closed without implementation by explicit user decision. Tickets 64–66 are
merged, and the original Ticket 56 Answer already records live selected-
configuration and bounded-search executions through the canonical backend. The
small consistency defects found by the accumulated regression run are assigned
to reopened Ticket 56 so they are fixed before Ticket 57. This ticket's larger
restart/cancellation/cache/browser qualification matrix will not be duplicated.
