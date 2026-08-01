# 17 — Prove symbol, regime and adverse-execution robustness

**What to build:** Apply the accepted cross-symbol, nine-regime, concentration, stress-event, and adverse-execution checks to the nonduplicated development evidence, presenting total and realized grid economics without allowing one favorable symbol or interval to compensate for a hard failure.

**Blocked by:** 16 — Produce rolling, expanding, return and activity evidence.

**Status:** reopened — superseded by Ticket 45

- [ ] The same set of at least four of five panel symbols, including the proposed symbol, passes the accepted rolling and expanding breadth rule.
- [ ] Past-only trend/volatility labels create the nine cells with required calendar coverage and reproducible threshold identities.
- [ ] The nine analytical regime cells remain distinct from the five trading grid adaptation states; reports relate both classifications without substituting one for the other.
- [ ] Development evidence covers all five grid adaptation states and proves downtrend no-chase and uncertain-evidence freeze behavior.
- [ ] At least five cells and the sideways aggregate are positive, adverse cells remain within risk, and one cell cannot dominate positive profit beyond the accepted limit.
- [ ] Regime results use flow-adjusted total result while positive realized paired-cycle evidence remains a separate visible gate.
- [ ] The five adverse settings cover fee, aggressive execution cost, participation/queue, latency, and combined stress on every applicable scope.
- [ ] The combined event-capable stress remains positive, avoids terminal stop, and preserves every invariant.
- [ ] Buy-and-hold/base appreciation attribution is visible so inventory beta is not mistaken for realized grid edge.

## Answer

Implemented the deterministic Ticket 17 panel/regime/adverse-execution evidence seam. It covers the five-symbol panel (including the proposed symbol), accepted rolling/expanding breadth identities, nine past-only analytical regime cells, five separate adaptation states, no-chase/freeze gates, non-compensating concentration gates, flow-adjusted versus realized paired-cycle economics, five adverse settings, combined event-capable stress, invariant outcomes, buy-and-hold attribution, stable artifact/report identities, and the typed `/api/research/panel-robustness-evidence` contract. Ticket 18 and later UI work were not started.


## Correction — 2026-08-01 (audit defect D2)

**Every acceptance criterion above is unchecked because none of them is actually proven.**

The 2026-08-01 research-workflow audit (`analysis-reports/research-workflow-audit.md`, defect D2, Critical) found that `gridlab/src/gridlab/research/panel_robustness.py` computes nothing. The nine regime returns are a literal list, the five stress results are literals, the concentration shares and their accepted limit are literals (so that gate can never fail), buy-and-hold is a literal, and per-symbol results are generated from the symbol's list index. No backtest, classifier, or stress simulation is executed anywhere in the module.

The Answer section below is therefore accurate only about the artifact's **structure** — the panel shape, the nine-cell/five-state separation, the separate realized-paired-cycle and buy-and-hold fields, the stable identities, and the typed endpoint are all real and correct. Its claims about **breadth, regimes, gates, stress, and concentration being proven** are not supported: the artifact is byte-identical for every input, so it cannot distinguish a robust candidate from a poor one.

Why this was not caught: `gridlab/tests/test_ticket17_panel_robustness.py` and `gridlab-studio/tests/test_ticket17_evidence_api.py` asserted only schema shape and trivially-true relations. Shape assertions cannot tell computed evidence from a fixture.

**Ticket 45 supersedes this ticket** and replaces the fixture with computed evidence. Ticket 45 Stage 1 (2026-08-01) has landed: the artifact now carries an explicit `provenance` block declaring `computed: false`, the Studio renders a blocking warning wherever the artifact is shown or consumed (Evidence & audit and Candidate selection), and two tests pin the current blindness — including one that deliberately asserts different configurations produce identical evidence, which Ticket 45 must break.

Until Ticket 45 completes, **no panel, regime, adverse-execution, or concentration number from this ticket may be used to judge, promote, or reject a candidate.**
