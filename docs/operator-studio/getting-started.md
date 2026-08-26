# Getting started

Open `http://127.0.0.1:8000/studio/` and select the **Research** workspace. Start by choosing the outcome you need; the Studio has several connected workflows, not one universal sequence.

![Operator Studio Experiments setup](images/experiments.png "Experiments setup screen")

## Choose your workflow

| Goal | Start | Execution | Result location |
|---|---|---|---|
| Test one configuration on verified history | Data | Experiments | Runs |
| Test one configuration quickly on generated prices | Experiments → Synthetic sandbox | Experiments | Runs |
| Test the dynamic regime-aware grid | Data | Grid Lab | Grid Lab |
| Validate robustness and select a research candidate | Data + frozen configuration | Evidence & audit | Candidate selection |
| Run a separate long-running adaptive study | Research jobs | Research jobs | Research jobs |

## Workflow A: one verified historical experiment

### 1. Data

1. Open **Data** and choose the symbol.
2. Inspect downloaded coverage, gaps, excluded malformed rows and quality findings.
3. Choose a **verified range**. A downloaded analysis range is descriptive; only a continuous verified range is admitted for strict replay.
4. Send or select that dataset for Experiments.

**Output:** dataset identity, range identity, symbol, interval and replay readiness.

### 2. Configuration

Open **Experiments** and confirm:

- production replay mode and the selected symbol/range;
- initial quote capital and seed base inventory;
- fixed or adaptive grid, bounds/range policy, rung prices and spacing;
- fixed quote allocated per order;
- maker/taker fees;
- global stop-loss and execution assumptions.

The browser previews and validates fields, but the backend owns the effective configuration and rejects inadmissible combinations.

### 3. Execution

Select **Run experiment**. The backend creates a durable Experiments job, validates the dataset/configuration identities and performs the replay. The Experiments screen reconnects to the job automatically; the operator does not need to copy an internal job identifier.

### 4. Result

Open **Runs** and select the completed experiment. Review:

- net result and benchmark context;
- completed paired cycles;
- fees and maximum drawdown;
- base holdings, quote holdings and terminal disposal;
- fills, managed orders and causal overlays;
- warnings, gates and provenance.

**Runs currently contains completed Experiments jobs only.** Grid Lab runs and adaptive Research jobs remain in their own screens.

```mermaid
flowchart LR
  D[Data<br/>quality and verified range] --> C[Experiments<br/>configuration]
  C --> X[Durable experiment<br/>backend replay]
  X --> R[Runs<br/>result and evidence]
  R -. two or more results .-> P[Compare<br/>partial implementation]
```

## Workflow B: quick synthetic experiment

1. Open **Experiments** and choose **Synthetic sandbox**.
2. Select the generated scenario and configure capital, grid, costs and safety limits.
3. Run the experiment and inspect the completed record in **Runs**.

Synthetic input is useful for functional checks and controlled scenarios. It is not verified market history and is not eligible candidate evidence.

## Workflow C: regime-aware Grid Lab replay

1. In **Data**, identify a verified production range.
2. Open **Grid Lab** and select the dataset/range with strict replay readiness enabled.
3. Choose **Regime aware**.
4. Configure range construction, spacing, classifier indicators, transition gates and allowed actions.
5. Select **Review run configuration** and inspect the backend-owned effective configuration.
6. Select **Run backtest** and follow the durable job in **Grid Lab**.
7. Inspect indicator snapshots, raw/confirmed states, grid plan epochs, transitions, blocked actions, fills, cycles, fees, warnings and terminal results.
8. Where available, request Fixed and legacy price-drift baselines over the same replay input.

The result stays in **Grid Lab**; it does not appear in Runs. See [Regime-aware configuration in detail](research/grid-lab-regime-aware.md).

```mermaid
flowchart LR
  D[Data<br/>verified replay input] --> G[Grid Lab<br/>regime-aware configuration]
  G --> V[Backend review<br/>effective configuration]
  V --> J[Durable Grid Lab replay]
  J --> E[Grid Lab evidence<br/>epochs, transitions and result]
  E --> B[Fixed and legacy baselines]
```

## Workflow D: validation and candidate selection

This workflow starts only after the dataset and strategy configuration are intentional and stable.

1. Open **Evidence & audit** with a calendar-backed dataset and the chosen base configuration.
2. Run **chronological walk-forward validation**. This tests repeated past-training/following-evaluation folds and keeps rolling-window evidence separate from expanding-window sensitivity.
3. Review its fold results, gates, provenance and failure reasons.
4. Run **panel, regime and adverse-execution robustness**. This evaluates cross-symbol breadth, analytical regime coverage and declared execution stresses.
5. Review every independent gate and any unverified sections.
6. Open **Candidate selection**. Run the bounded deterministic search using those exact two validation results.
7. Review rejected trials, ranking reasons and whether a candidate is eligible for later sealed qualification preparation.

Candidate selection is research evidence. It does not start Paper, Testnet or live trading.

```mermaid
flowchart LR
  D[Data + frozen base configuration] --> W[Chronological<br/>walk-forward validation]
  W --> P[Panel, regime and<br/>execution robustness]
  P --> S[Bounded candidate selection]
  S --> Q[Later sealed qualification preparation]
```

## Separate job families

Experiments, Grid Lab, adaptive Research jobs, archive synchronization and robustness jobs have different inputs and result contracts. The Studio does not yet provide one universal job or result browser. Follow each job in the screen that created it.
