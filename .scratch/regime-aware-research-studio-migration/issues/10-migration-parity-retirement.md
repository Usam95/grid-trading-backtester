# 10 — Prove parity and retire replaced Research routes

**What to build:** Complete the migration by proving that every accepted current
Research capability has a tested destination in Data, Research, Results, or
Candidates, then remove only the superseded UI paths while retaining backend
compatibility where still required.

**Blocked by:** 02 — Bind Data selections to Research projects; 03 — Deliver
guided regime-aware configuration; 04 — Store and reuse identified benchmark
results; 05 — Configure and execute durable parameter search; 06 — Consolidate
completed work in Results; 07 — Add the interactive grid and trade evidence
explorer; 08 — Integrate comparison, robustness, and audit evidence; 09 — Record
candidate decisions and prepare handoff.

**Status:** ready-for-agent

## Current problem

Additive migration temporarily leaves old and new Research navigation together.
Removing old routes too early risks losing capabilities or evidence links;
retaining them indefinitely creates duplicate concepts, split state, and operator
confusion.

## Required behaviour

- Produce a parity matrix mapping every current Research destination and accepted
  behaviour to its new destination, backend contract, automated verification, and
  documentation.
- Cover Experiments, Grid Lab modes and configuration review, completed Runs,
  comparison, Data acquisition/analysis, all durable research job families,
  Evidence & audit, Candidate selection, deep links, identities, downloads where
  applicable, errors, cancellation, reconnection, and accessibility.
- Run old and new paths side by side against identical declared inputs and prove
  equivalent backend requests, identities, job/result artifacts, and gate
  outcomes where equivalence is required.
- Resolve bookmarked old URLs through an explicit redirect or compatibility view
  that preserves project/result context. Do not silently strand existing records.
- Remove duplicated browser state, calculations, navigation entries, styles, and
  tests only after the parity row is proven. Keep documented backend compatibility
  wrappers if external or historical callers still require them.
- Update operator documentation and screenshots to the consolidated workflow and
  clearly mark static/legacy drift grids as benchmarks.
- Preserve Operations navigation and authority separation unchanged.

## Acceptance criteria

- [ ] Every parity-matrix row has a named new destination and passing evidence;
  unresolved rows block retirement.
- [ ] Identical old/new submissions reach the same canonical backend seam and
  produce matching identities/evidence, or the documented intentional difference
  is approved and tested.
- [ ] Existing project, job, run, benchmark, evidence, and candidate deep links
  remain reachable after navigation retirement.
- [ ] No browser financial calculation, dataset-readiness inference, duplicate job
  store, or candidate-ranking policy remains.
- [ ] Old Research navigation and superseded components are removed only after
  all affected focused tests and browser workflows pass.
- [ ] Documentation, glossary usage, accessibility, responsive navigation, and
  production build are verified.
- [ ] The final Answer lists retained compatibility wrappers and the condition for
  any later removal.

## Non-goals

- Do not redesign the backend engine or research evidence semantics.
- Do not remove historical artifacts or production archive data.
- Do not expand into Operations, qualification execution, or live trading.

## Verification and handoff

Run the directly affected backend/frontend suites and the complete migrated
Research browser workflow. Use the situation-aware verifier at a proportionate
profile. Run the historical complete baseline gate only if this ticket's final
acceptance or the user explicitly requires merge/release verification.

