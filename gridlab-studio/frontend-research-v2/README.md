# GridLab Research Studio V2 (frontend)

GridLab Research Studio V2 is the independently built, sketch-aligned
**current Research** frontend. The superseded Classic Research shell and routes
have been removed. The existing Operations workspace remains a separate surface
in the typed `frontend-typed/` Studio. Both frontends share the authoritative
**Shared Studio backend** (`../backend`, FastAPI + the
`gridlab` engine + durable stores + evidence). V2 owns presentation, routing,
and typed API orchestration only; it holds no financial, dataset, job, evidence,
or runtime authority.

Research now runs at `/research-v2/`; Operations remains available separately
at `/studio/`. Ticket 61 is **claimed and incomplete** pending its required full
checks and completion evidence. This cutover does not assert Classic parity as
the basis for retirement. The current readiness snapshot and matrix are
maintained in the [Research Studio V2 UI contract](../../.scratch/grid-trading-mvp-implementation/research-studio-v2-ui-contract.md).

## Frontend surfaces

| Generation | Source | Served at | Composition |
| --- | --- | --- | --- |
| Operations Studio | `../frontend-typed/` | `/studio/` | Existing typed Operations workspace |
| Research Studio V2 | `frontend-research-v2/` (this app) | `/research-v2/` | Current Research workspace: Data → Research → Results → Candidates |

Both are static builds mounted by `../backend/app.py`
(`frontend-typed-dist/` → `/studio`, `frontend-research-v2-dist/` →
`/research-v2`). The V2 dist is generated and ignored by Git. Build it before
starting the backend, and rebuild after V2 source changes; otherwise the backend
has no current V2 files to serve. V2 uses hash routing, so a copied deep link or
a refresh sends only `/research-v2/` to the server and still restores the exact
project and destination.

## Current implemented workflow

V2 currently supports a real project-scoped workflow through Data, Research,
and Results. These are backend-owned capabilities, not generic placeholders:

- **Project shell:** create/reopen projects, optimistic revision handling,
  hash deep links, refresh/reopen context, and lifecycle state.
- **Data:** backend-listed symbols and archive readiness; explicit analysis
  versus strict-replay range choice; project-bound data selection; acquisition,
  cancellation, reconnect, provenance, and exact blocking reasons. The browser
  does not invent dataset availability or substitute a symbol.
- **Configuration:** a backend-owned 60-field regime-aware catalogue with
  Guided and Advanced presentations, conditional disclosure for range/spacing/
  sizing policies, validation, review, and immutable project/data-bound save.
- **Benchmarks:** project-scoped benchmark definitions, identity-sealed
  execution inputs, compatible comparison, durable lifecycle, cancellation,
  cache reuse, reattachment, and explicit historical/unverified limitations.
- **Search:** selected-configuration and bounded parameter-search planning;
  backend domain/admission checks; deterministic identity; durable progress,
  cancellation, restart/reattach, compact outcomes, immutable result artifacts,
  and persistent project-scoped job visibility across navigation.
- **Results:** backend-owned catalogue filtering/sorting, lifecycle/progress,
  exact job/family/candidate/result identities, deep-linked selected results,
  provenance, accounting, gates, limitations, benchmark differences when
  compatible, and on-demand integrity-checked section retrieval. The current
  detail surface is an honest interim evidence viewer and still exposes some
  loaded partitions as JSON.

The V2 frontend renders typed backend facts. It does not calculate financial
metrics, infer readiness, rank candidates, create evidence, or grant authority.
Use canonical terms such as base asset, quote asset, base holdings, grid
inventory, grid allocation, run, grid plan epoch, paired rung sell, and terminal
disposal when describing evidence.

## Remaining V2 product frontier

Tickets 58 and 59 are integrated. Ticket 60 supplies the Candidates workflow;
Ticket 61 owns the cutover follow-through and retirement completion checks:

- [Ticket 58 — interactive grid and trade evidence explorer](../../.scratch/grid-trading-mvp-implementation/issues/58-grid-trade-evidence-explorer.md): integrated; immutable selected-result evidence, exact drill-down, bounded market-series loading and explicit unavailable-cycle states.
- [Ticket 59 — comparison, robustness, and audit evidence](../../.scratch/grid-trading-mvp-implementation/issues/59-comparison-robustness-evidence.md): integrated; exact candidate-bound evidence, backend gates and audit navigation. Failed economic gates remain visible.
- [Ticket 60 — candidate decision and handoff](../../.scratch/grid-trading-mvp-implementation/issues/60-candidate-decision-handoff.md): backend-ranked Candidates review, immutable rationale and alternatives, and preparation-only handoff. Missing or stale evidence, incomplete inspection coverage and exposed or consumed holdouts block eligibility.
- [Ticket 61 — migration parity and retirement](../../.scratch/grid-trading-mvp-implementation/issues/61-migration-parity-retirement.md): claimed and incomplete. The user-directed Research cutover is in place and Operations remains separate; full required checks and completion evidence are still outstanding. Do not claim Ticket 61 complete yet.

The complete evidence-product claim is therefore **not ready**. Candidate
decision and promotion readiness are also **not ready**: an attractive result,
a populated section, or a UI state cannot substitute for backend-ranked
admissibility, complete evidence, hard gates, immutable identities, and the
required handoff record. Ticket 118's current reserved historical interval is
exposed under Ticket 114; software workflow verification does not make that
interval unseen or grant qualification.

Candidate handoff uses only an explicitly configured existing canonical holdout
database (`GRIDLAB_HOLDOUT_DATABASE`). An absent or invalid authority remains
unavailable. Complete inspection coverage requires an immutable backend inventory
proof for the project and Search family; the browser cannot supply that proof.
Unknown legacy or manual inspection history remains incomplete.
See [candidate decisions and handoff](../docs/candidate-decisions.md) for the
inventory review commands and the separate holdout authority boundary.

The normal browser command also runs the isolated Ticket 60 selection test.
Its separate `playwright.ticket60.config.ts` server supplies clearly labelled
synthetic upstream evidence while exercising real candidate policy, API and
SQLite decision persistence. These fixtures are software tests, not research
or promotion evidence.

## Capacity and audit follow-up

[Ticket 92](../../.scratch/grid-trading-mvp-implementation/issues/92-complete-research-capacity-qualification.md)
resolved the capacity decision as **BOUNDED**, not generally qualified. The
backend admits one selected canonical replay up to 525,600 bars and a bounded
search envelope up to 512 canonical replays, with one heavy job at a time.
Compact staged orchestration may hold up to 10,000 compact rows, but the full
10,000-trial canonical replay is explicitly **UNQUALIFIED** and rejected before
execution. Earlier [Ticket 79](../../.scratch/grid-trading-mvp-implementation/issues/79-qualify-multi-year-research-capacity.md)
and Ticket 81 evidence remains partial/environment-specific; resource, cloud,
venue-cost, production-log, and incident-history claims must not be generalized
from this research workstation.

The audit follow-up is tracked in the [implementation map](../../.scratch/grid-trading-mvp-implementation/map.md):

- [Ticket 90](../../.scratch/grid-trading-mvp-implementation/issues/90-restore-deterministic-v2-verification-gates.md) is resolved and restored deterministic browser/benchmark-reuse verification.
- [Ticket 91](../../.scratch/grid-trading-mvp-implementation/issues/91-add-persistent-v2-durable-job-visibility.md) is resolved and adds backend-owned cross-navigation job visibility.
- Ticket 92 is resolved as the bounded capacity decision above.
- [Ticket 93](../../.scratch/grid-trading-mvp-implementation/issues/93-synchronize-v2-readiness-documentation.md) synchronizes this README, the contract, the map, and the current readiness claims.

Known debt remains unresolved unless a separate fix proves otherwise: Pydantic
`schema` field-shadow warnings, Starlette/httpx TestClient and FastAPI
`on_event` deprecations, Node colour-environment warnings in browser tooling,
and the hard-coded `Audited XRPEUR legacy price-drift result` historical label.
The repository also references `docs/adr/`, but that directory/index is absent
in this checkout; this documentation does not invent an ADR decision.

## Research-only authority boundary

V2 is an evidence-producing research workspace. Nothing in this README, the V2
contract, a backtest, a benchmark, a search result, or a candidate screen grants
Paper, Testnet, live-trading, operating-system, package-admission, or automatic
promotion authority. Qualification and any later operational authority require
separate backend/runtime/infrastructure evidence and explicitly authorized
workflows. The separate Operations surface remains outside the V2 Research
authority boundary.

## Backend sharing boundary

V2 speaks only to the Shared Studio backend through typed ports and the generated
OpenAPI contract. The main project endpoints are:

- `GET /api/studio/research/projects`
- `POST /api/studio/research/projects`
- `GET /api/studio/research/projects/{id}`
- `PATCH /api/studio/research/projects/{id}` (optimistic `expected_revision`)
- project-scoped data, configuration, benchmark, search, durable-job summary,
  and Results routes implemented by [the typed V2 client](src/research/client.ts)

Types come from the single backend-exported OpenAPI contract
(`openapi.json` → `src/api/schema.d.ts`), regenerated with
`pnpm run contracts:generate`. There is no V2-only project store or second job
store.

## Local development

```powershell
# One-time (uses the repo-pinned toolchain)
pnpm install
pnpm run build       # required before backend serving; writes ignored ../frontend-research-v2-dist

# Dev server (proxies /api to the backend on 127.0.0.1:8000)
pnpm run dev          # http://127.0.0.1:5174/research-v2/

# Run the Shared Studio backend separately, e.g.:
#   python ../run.py            # serves Operations at /studio/ and Research V2 at /research-v2/
```

## Commands (independently runnable)

```powershell
pnpm run typecheck            # tsc -b
pnpm run test                 # Vitest unit + architecture-isolation tests
pnpm run build                # tsc -b && vite build -> ../frontend-research-v2-dist
pnpm run test:browser         # builds V2, runs the real-backend Playwright flow
pnpm run contracts:generate   # regenerate src/api/schema.d.ts from openapi.json
```

`pnpm run test:browser` starts the real Shared Studio backend on port 8014 and,
if the Classic dist is missing, builds it once so the both-surfaces probe is
honest. Browser tests exercise real project persistence — create → open →
navigate → refresh → reopen, a stale-revision refusal, narrow-viewport
behaviour, and that both `/research-v2/` and `/studio/` are served. Ticket 90's
focused browser gate also verifies project-scoped benchmark requests and
durable reuse synchronization.

## Architecture isolation

`src/architecture.test.ts` is an executable guard: it fails if any V2 source
references the Classic frontend directory/build output or imports outside its
own `src` tree. Do not import Classic React components, its shell, page modules,
or global stylesheet.
