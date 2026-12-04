# Gridlab Studio

The canonical typed Operator Studio for the **[gridlab](../gridlab)** research
and grid-trading engine. FastAPI owns calculations, datasets, durable jobs, and
evidence; the React/TypeScript frontend renders those backend-owned results.

The default browser surface is `http://127.0.0.1:8000/studio/`. Research is now
served by Research Studio V2; the superseded Classic Research shell and routes
have been removed. The existing Operations workspace remains a separate surface
in the typed Studio. The retired vanilla-JavaScript Strategy Lab is sealed and
returns HTTP 404 at `/legacy/` unless the operator deliberately enables it for a
local session.

### Frontend surfaces

The Research and Operations frontends share one authoritative backend:

- **Operations Studio** (`frontend-typed/`, served at `/studio/`) — the
  existing typed Operations workspace. Operations remains separate from the
  V2 Research workflow.
- **Research Studio V2** (`frontend-research-v2/`, served at `/research-v2/`) —
  the light, horizontally structured Research frontend organized around Data
  → Research → Results → Candidates. It is the current Research surface. See
  [`frontend-research-v2/README.md`](frontend-research-v2/README.md) for its
  local URLs, build/test commands, and backend-sharing boundary.

Both are static builds mounted by `backend/app.py`. The **Shared Studio backend**
stays authoritative for both. Ticket 61 is claimed and remains incomplete while
its required full checks and completion evidence are outstanding; do not treat
the Research cutover as a completed Ticket 61 acceptance.

---

## Why this exists

`gridlab` is the venue-independent engine and research foundation.
`gridlab-studio` provides the typed operator interface without moving financial
or evidence authority into the browser:

- **One source of truth.** The studio never re-implements defaults or validation — it
  forwards a declarative spec straight into gridlab's `run_backtest(spec)` facade and
  research functions. If the engine changes a default, the studio follows automatically.
- **Typed browser boundary.** React/TypeScript consumes generated backend
  contracts and does not independently calculate financial evidence or readiness.
- **Durable workflows.** Research and Experiments jobs remain resumable and
  identity-bound through the backend-owned Studio store.

---

## Quick start

From this directory (inside the dev environment / a venv with Python 3.12):

```bash
pip install -e .          # installs gridlab-studio + gridlab (editable, from ../gridlab)
pnpm --dir frontend-research-v2 install
pnpm --dir frontend-research-v2 run build  # required: creates ignored V2 dist served at /research-v2/
python run.py             # opens the typed Studio at http://127.0.0.1:8000/studio/
```

Build the V2 frontend before starting the backend whenever its generated
`frontend-research-v2-dist/` output is absent or stale. That output is ignored
by Git, so a fresh checkout does not contain the V2 files for the backend to
serve.

Useful flags:

```bash
python run.py --port 8011         # pick a port
python run.py --no-open           # don't auto-open the browser
python run.py --reload            # auto-reload on backend changes (dev)
python run.py --host 0.0.0.0      # expose on the network
```

You can also run the ASGI app directly:

```bash
uvicorn backend.app:app --port 8000
# or, via the console script installed by pip:
gridlab-studio
```

### Deliberate legacy access

The old vanilla Strategy Lab remains as a characterization reference, but it is
not started or reachable by default. For a single deliberate local session:

```powershell
$env:GRIDLAB_ENABLE_LEGACY_STUDIO='1'
python run.py --no-open
```

Then open `http://127.0.0.1:8000/legacy/`. Remove the environment variable or
restart without it to seal the legacy surface again.

---

## Architecture

```
                ┌────────────────────────────────────────────┐
  Browser  ◄───►│  FastAPI (backend/app.py)                  │
  (typed SPA)   │   /api/*   → backend services → gridlab     │
                │   /studio/ → typed React build              │
                │   /legacy/ → sealed legacy reference       │
                └────────────────────────────────────────────┘
```

- **`backend/app.py`** — FastAPI routes (`/api/*`) plus static mounts for the typed
  Studio and explicitly gated legacy reference. The mounts are added *last* so
  API routes always win. A `_guard` wrapper turns
  engine `ValueError`/`KeyError` into clean HTTP 400s; Pydantic field violations return
  422 automatically.
- **`backend/schemas.py`** — Pydantic request models. Every nested config block mirrors a
  gridlab config object but keeps **all fields optional**. `BacktestRequest.to_spec()`
  dumps with `exclude_none=True` and drops empty blocks, so gridlab stays the single
  source of defaults.
- **`backend/service.py`** — the only module that talks to gridlab. It drives the engine
  directly (not just the facade) to build a rich, JSON-safe payload: down-sampled and
  **index-aligned** equity / price / benchmark / drawdown curves, trade markers mapped to
  positions in the down-sampled array, an opinionated verdict, plain-English insights, and
  the research transforms (heatmap, walk-forward folds, Monte-Carlo histogram).
- **`backend/presets.py`** — 5 curated presets, per-metric metadata (label / format /
  good-direction / help text), the headline-metric list, and the grid-trading guide that
  powers the Learn tab. This is the "informative" backbone.
- **`frontend-typed/`** — the canonical React/TypeScript/Vite source.
- **`frontend-typed-dist/`** — the built typed Studio served under `/studio/`.
- **`frontend-research-v2/`** — the current Research Studio source; build it
  before serving so the ignored `frontend-research-v2-dist/` mount exists.
- **`frontend/`** — the sealed vanilla-JavaScript characterization reference,
  available under `/legacy/` only with explicit local opt-in.

### Frontend modules

| File | Responsibility |
|------|----------------|
| `js/app.js` | App controller: state, routing (Lab / Research / Learn), dashboard assembly |
| `js/charts.js` | Chart.js builders (all in down-sampled "position space" so curves + markers align) |
| `js/schema.js` | Declarative field schema → config accordion + live grid-ladder preview |
| `js/ui.js` | Reusable components (KPI, verdict banner, sortable table, accordion, toasts…) |
| `js/api.js` | Tiny REST client + report blob download |
| `js/format.js` | Number/price/percent formatters + DOM helpers |

---

## API reference

All compute endpoints accept JSON and return JSON. The `spec` shape is the same one
gridlab's facade consumes; every field is optional and falls back to an engine default.

| Method | Path | Body | Returns |
|--------|------|------|---------|
| `GET`  | `/api/health` | — | service status |
| `GET`  | `/api/meta` | — | presets, default spec, metric metadata, enums, objectives, guide |
| `POST` | `/api/backtest` | `{spec, options}` | metrics, aligned series, benchmarks, trades, insights, verdict |
| `POST` | `/api/grid-preview` | `{spec}` | grid rung prices for the live ladder |
| `POST` | `/api/report` | `{spec}` | standalone HTML report (file download) |
| `POST` | `/api/research/grid-search` | `{base, space, objective, maximize, top_k}` | leaderboard + 2-axis heatmap |
| `POST` | `/api/research/walk-forward` | `{base, space, n_splits, objective}` | IS/OOS folds + summary |
| `POST` | `/api/research/monte-carlo` | `{base, method, n_sims, seed}` | percentiles + return-distribution histogram |
| `GET`  | `/api/studio/catalogs/binance/eur` | optional `refresh=true` query | current production/Testnet EUR compatibility catalog, coverage, and liquidity evidence |
| `POST` | `/api/studio/datasets/binance/preview` | symbol, `1m`, and a bounded UTC range | official source objects, sizes, and expected SHA-256 values |
| `POST` | `/api/studio/datasets/binance/import` | a server-owned preview identity | verified source evidence, typed Parquet, and an immutable dataset manifest |
| `POST` | `/api/studio/backtests/manifested` | dataset identity and backtest specification | deterministic result fingerprint with production-history provenance |

The typed Studio at `/studio/` discovers the current public Binance Spot EUR symbols
that are compatible with both production and Testnet, then exposes their official
production-history coverage and bounded liquidity evidence. Public compatibility does
not prove that an authenticated German account may trade a symbol; the operator must
confirm account permissions separately. The only admitted candle interval is `1m`.

The Studio and backend permit at most seven complete UTC days, seven archive objects,
and 256 MiB per request by default. Deployments can tighten those caps with
`GRIDLAB_DATA_MAX_DAYS`, `GRIDLAB_DATA_MAX_OBJECTS`, and `GRIDLAB_DATA_MAX_BYTES`.
Source ZIPs and checksum evidence are retained beside normalized Parquet under the
ignored local `.studio/datasets` store. A gap, duplicate, invalid timestamp era,
replaced sidecar, corrupt archive, or checksum mismatch prevents admission; no
interpolation or silent repair is performed. Testnet history is never presented as
production economic evidence.

### Example: run a backtest

```bash
curl -s http://127.0.0.1:8000/api/backtest \
  -H "Content-Type: application/json" \
  -d '{
        "spec": {
          "symbol": "ETHUSDT",
          "grid": {"levels": 16, "lower": 90, "upper": 110, "spacing": "geometric"},
          "sizing": {"mode": "fixed_quote", "value": 50},
          "data": {"kind": "synthetic", "n": 2000, "regime": "range", "seed": 11}
        },
        "options": {"include_trades": true}
      }'
```

Key response fields: `metrics` (all engine metrics), `series` (aligned down-sampled
curves), `benchmarks.buy_and_hold` / `benchmarks.dca`, `trades` (with `entry_x`/`exit_x`
positions for chart markers), `insights` (list of plain-English notes), and `verdict`
(`label` / `tone` / `score` / `max_score`).

> **Using your own price data?** Set `data.kind = "dataframe"` and pass OHLCV rows in
> `data.records` (list of `{timestamp, open, high, low, close, volume}` dicts).

---

## Building your own frontend / API consumer

The SPA in `frontend/` is one consumer of the API — nothing about the backend is tied to
it. To build a different UI (React, mobile, a Jupyter dashboard…):

1. Call `GET /api/meta` once on load to get presets, the default spec, metric metadata,
   enum choices, and objective list — enough to render a full configurator generically.
2. Let the user edit a copy of `default_spec`; clear a field to fall back to the engine
   default (the backend ignores `null`/missing values).
3. `POST /api/backtest` to run; render `series` (already aligned and down-sampled for
   direct charting), `metrics`, `benchmarks`, `verdict`, and `insights`.
4. Use the `/api/research/*` endpoints for sweeps, walk-forward and Monte-Carlo.

CORS is open (`*`) so a separate dev server can call the API directly.

---

## Testing

```bash
python -m pytest tests/ -q
```

Routine acquisition and replay tests use generated, bounded archive fixtures. The real
network acceptance downloads exactly one fixed official object (`BTCUSDT`, Spot `1m`,
`2025-01-01` UTC) and is opt-in:

```bash
GRIDLAB_REAL_BINANCE_ACCEPTANCE=1 python -m pytest \
  gridlab/tests/test_binance_archive_network.py -q
GRIDLAB_REAL_BINANCE_BROWSER=1 pnpm --dir gridlab-studio/frontend-typed run test:browser
```

`tests/test_api.py` exercises every route end-to-end via FastAPI's `TestClient`
(no live server needed), with small/fast deterministic specs. It also checks the
critical invariants: aligned series lengths, trade-marker positions inside the
down-sampled range, leaderboard sort order, heatmap dimensions, and validation → 422.

### Browser smoke test (optional)

The typed Studio browser workflows are tested with Playwright. To repeat against
a locally running backend:

```bash
pip install playwright && python -m playwright install chromium
# start the server, then drive http://127.0.0.1:<port>/studio/
```

---

## Project layout

```
gridlab-studio/
├── backend/
│   ├── app.py          # FastAPI routes + typed and gated-legacy mounts
│   ├── schemas.py      # Pydantic request models (all-optional → exclude_none)
│   ├── service.py      # the only module that talks to gridlab
│   └── presets.py      # presets, metric metadata, grid-trading guide
├── frontend-typed/     # canonical React/TypeScript source
├── frontend-typed-dist/# built typed Studio served at /studio/
├── frontend/           # sealed vanilla-JS legacy reference
├── tests/test_api.py
├── run.py              # launcher (opens /studio/)
└── pyproject.toml
```

---

## Relationship to gridlab

`gridlab-studio` depends on `gridlab` as an editable local package
(`[tool.uv.sources] gridlab = { path = "../gridlab", editable = true }`). The studio adds
**no trading logic** — all simulation, metrics, benchmarks, and research live in gridlab.
Keep both in the same parent folder so the editable path resolves.
