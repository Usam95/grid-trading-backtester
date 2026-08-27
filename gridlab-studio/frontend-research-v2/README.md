# GridLab Research Studio V2 (frontend)

The independently built, sketch-aligned **Research Studio V2** frontend. It is a
sibling to the Classic `frontend-typed/` Operator Studio, not a view inside it.
Both frontends share the same authoritative **Shared Studio backend**
(`../backend`, FastAPI + the `gridlab` engine + durable stores + evidence). V2
owns presentation, routing, and typed API orchestration only — it holds no
financial, dataset, job, evidence, or runtime authority.

Research frontend **cutover has not occurred**: Classic `/studio/` remains the
default surface and is unchanged.

## Two frontend generations

| Generation | Source | Served at | Composition |
| --- | --- | --- | --- |
| Classic Studio | `../frontend-typed/` | `/studio/` | Dark/gold shell, left sidebar, Research + Operations |
| Research Studio V2 | `frontend-research-v2/` (this app) | `/research-v2/` | Light workspace, horizontal Data → Research → Results → Candidates |

Both are static builds mounted by `../backend/app.py`
(`frontend-typed-dist/` → `/studio`, `frontend-research-v2-dist/` →
`/research-v2`). V2 uses hash routing, so a copied deep link or a refresh sends
only `/research-v2/` to the server and still restores the exact project and
destination.

## Backend sharing boundary

V2 speaks only to Ticket 52's project spine on the Shared Studio backend:

- `GET /api/studio/research/projects`
- `POST /api/studio/research/projects`
- `GET /api/studio/research/projects/{id}`
- `PATCH /api/studio/research/projects/{id}` (optimistic `expected_revision`)

Types come from the single backend-exported OpenAPI contract
(`openapi.json` → `src/api/schema.d.ts`, regenerated with
`pnpm run contracts:generate`). There is no hand-maintained duplicate model and
no V2-only project store. Data, regime-aware configuration, search, results,
evidence, and candidate work are honest placeholders for later tickets.

## Local development

```powershell
# One-time (uses the repo-pinned toolchain)
pnpm install

# Dev server (proxies /api to the backend on 127.0.0.1:8000)
pnpm run dev          # http://127.0.0.1:5174/research-v2/

# Run the Shared Studio backend separately, e.g.:
#   python ../run.py            # serves /studio/ and, once built, /research-v2/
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
behaviour, and that both `/research-v2/` and `/studio/` are served.

## Architecture isolation

`src/architecture.test.ts` is an executable guard: it fails if any V2 source
references the Classic frontend directory/build output or imports outside its own
`src` tree. Do not import Classic React components, its shell, page modules, or
global stylesheet.
