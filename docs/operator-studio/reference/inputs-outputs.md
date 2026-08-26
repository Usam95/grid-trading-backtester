# Inputs and outputs

| View | Primary inputs | Backend record or output | Connected next step |
|---|---|---|---|
| Data | Archive symbol, downloaded range, analysis start/end, chart point limit | Dataset identity, descriptive analysis, quality findings, verified replay ranges, archive synchronization jobs | Select a verified range for Experiments, Grid Lab, or evidence work |
| Experiments | Run kind, dataset/range or synthetic scenario, grid allocation, grid setup, costs, safety limits | Durable Experiments job and completed `StudioBacktestRun` | Runs |
| Grid Lab | Backend dataset selection, strict-readiness choice, adaptation mode, regime policy and transition/action configuration | Durable Grid Lab run, effective configuration, grid plan epochs, transitions, engine/dataset evidence, baseline comparison | Inspect in Grid Lab; use the evidence to refine the declared configuration |
| Runs | Completed Experiments job identity | Detailed completed Experiments result and causal overlays | Compare when multiple sealed records and controls are available |
| Compare | Two or more sealed result records, once selection is implemented | Current UI is a partial comparison placeholder | No promotion decision may be inferred |
| Research jobs | Current adaptive base specification, dataset context, fee identity, job identity | Long-running adaptive Research job and sealed evidence; archive jobs are also shown | Evidence review or configuration refinement |
| Evidence & audit | Calendar-backed dataset, base specification, chronological-fold policy, panel/regime/stress contract | Chronological and robustness validation results, provenance, gates and unverified-section reasons | Candidate selection |
| Candidate selection | Exact upstream validation results and dataset identities, deterministic seed/budget and bounded search space | Candidate-selection record, trials, hard-gate results, rejection reasons and later-preparation eligibility | Later sealed qualification workflow; never automatic promotion |

Backend results carry stable identities, provenance, metrics, gates, lifecycle status, and errors. A result may be `computed`, incomplete, or unverified; read the provenance and gate fields rather than assuming that a populated card is authoritative.

The browser renders typed results. It does not recalculate financial metrics, invent dataset availability, or grant Paper/Testnet/live authority.
