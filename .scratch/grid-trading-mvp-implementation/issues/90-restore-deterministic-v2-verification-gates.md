# 90 — Restore deterministic V2 verification gates

**Type:** implementation / testing / research-studio

**What to build:** Make the Research Studio V2 verification baseline deterministic and release-trustworthy. A passing result must prove the intended project-scoped browser workflow and durable benchmark reuse behavior rather than depending on timing or accidentally reaching an unrelated backend fixture.

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

## Why this ticket exists

The V2 browser suite currently has one failed test because a project-scoped benchmark-jobs request includes a query parameter that the mock route does not match. The backend is correctly returning `Research project not found` for the unpersisted mock project, but the test is not exercising the intended benchmark workflow.

The benchmark-reuse regression is also not synchronized with the durable worker lifecycle. Its assertion can observe no execution when the worker has not started yet, or more than one execution when asynchronous work from a combined run is still settling. The test therefore cannot certify the cache/reuse contract even though the underlying production path is project-scoped and identity-bound.

This ticket is verification hardening. It must not duplicate Ticket 58's selected-result cache-scope or Results-port capability work; Ticket 58 remains the owner of those product-contract changes.

## Required behaviour

- The benchmark browser fixture intercepts the exact project-scoped request shape, including query parameters, and proves that all expected requests were handled by the fixture.
- Benchmark reuse tests wait on the durable job lifecycle with bounded polling rather than relying on daemon-thread scheduling.
- A completed compatible artifact is reused without starting a duplicate heavy execution; an identity change queues new work; a different project cannot read or reuse the first project's job or artifact.
- Test cleanup leaves no running worker or durable job that can contaminate a later test.
- The affected V2 verification commands pass with no known assertion failures. Existing framework warnings may remain only when recorded as explicit follow-up debt.

## Acceptance criteria

- [ ] The V2 benchmark browser test passes against the real backend harness and verifies benchmark selection, save response, project revision, and Search-stage readiness.
- [ ] The browser fixture uses a URL-aware project-scoped matcher and fails with a diagnostic if an expected request reaches the real backend unexpectedly.
- [ ] The benchmark-reuse regression waits for the first durable job to reach the required terminal state before asserting execution count.
- [ ] The reuse regression proves exactly one execution for a compatible completed artifact, a new execution for an economic/engine identity mismatch, and refusal across project boundaries.
- [ ] A concurrent-bind or equivalent race test proves that two equivalent submissions cannot create duplicate heavy work.
- [ ] The focused V2 frontend typecheck, unit suite, browser test, and focused benchmark backend suite pass from a clean test state.
- [ ] The ticket Answer records the exact commands, pass/fail counts, warnings, and any remaining test-environment limitations.

## Non-goals

- Do not implement the interactive grid/trade explorer; that remains Ticket 58.
- Do not add a second job store or replace the existing durable lifecycle.
- Do not weaken identity, project isolation, artifact integrity, or fail-closed admissibility rules to make tests pass.
- Do not run the complete historical baseline gate unless a release decision separately requires it.

## Verification and handoff

Use one focused red/green loop for the browser fixture and one isolated red/green loop for benchmark reuse. Then run the affected V2 frontend checks and focused backend regression once. Report whether any result is fixture-backed, canonical-engine-backed, or only a contract/adapter test.
