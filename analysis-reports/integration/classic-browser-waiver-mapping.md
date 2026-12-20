# Classic Research browser coverage mapping

Ticket 61 records the user's waiver of Classic Research UI parity. On 18 December
2026 the user confirmed that waiver and requested retained backend coverage for
the retired behaviors. The Operations Studio remains a supported browser surface.

This inventory records intended coverage; it is not a statement that the checks
have passed or that the migration is fully verified.

The retired Classic-only Playwright specs were removed under this waiver. The
Operations safety, controls and Testnet report specs and the migrated Research
project and evidence specs remain in the browser gate.

| Retired Classic concern | Retained backend or current Research coverage |
| --- | --- |
| Candle simulation limitations | `gridlab-studio/tests/test_candle_limitations_contract.py`; Research result limitation rendering in `frontend-research-v2/src/components/ResultsWorkspace.test.tsx` |
| Data and archive selection | `gridlab-studio/tests/test_ticket40_dataset_analysis.py`; `frontend-research-v2/tests/browser/research-v2-shell.spec.ts` |
| Classic Grid Lab navigation and layout | Current Research navigation and narrow layout in `frontend-research-v2/tests/browser/research-v2-shell.spec.ts`; Classic keyboard and layout parity is waived |
| Backtest execution and archive provenance | `gridlab-studio/tests/test_studio_contract.py`, `gridlab-studio/tests/test_production_data_contract.py` and `gridlab-studio/tests/test_ticket16_gridlab_evidence.py` |
| Regime evidence and fixed/legacy comparison | `gridlab-studio/tests/test_ticket47_adaptive_studio_backtest.py` and `gridlab-studio/tests/test_ticket55_benchmark_registry.py` |
| Durable adaptive research jobs | `gridlab-studio/tests/test_ticket15_research_jobs.py` |
| Durable experiment jobs | `gridlab-studio/tests/test_ticket41_experiments_jobs.py`; current durable-job navigation in `frontend-research-v2/tests/browser/research-v2-shell.spec.ts` |
| Panel robustness and cancellation | `gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py`; `gridlab-studio/tests/test_ticket17_evidence_api.py` |
| Adaptive backtest evidence | `gridlab-studio/tests/test_ticket47_adaptive_studio_backtest.py`; current result and grid-trade evidence browser tests in `frontend-research-v2/tests/browser/` |
| Project lifecycle and handoff restrictions | `gridlab-studio/tests/test_ticket52_research_projects.py`; current Research and Operations browser project tests |

The recorded waiver does not establish feature parity, economic qualification,
or authority for Paper, Testnet, or live trading. Fresh Search remains subject to
the existing fail-closed capacity guard and the separately approved workload
restriction. No test in this mapping authorizes bypassing either condition.
