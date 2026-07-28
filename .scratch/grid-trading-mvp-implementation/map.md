# Grid trading MVP implementation map

## Decisions so far

- Ticket 38 — Studio workflow hierarchy: experiments own setup and result interpretation; Runs, Compare, Data, Research jobs, and Evidence & audit are separate customer-facing research destinations.
- Ticket 39 — Evidence & audit consumes Ticket 16 walk-forward and Ticket 17 panel/regime/stress artifacts without duplicating backend decisions or granting promotion authority.
- Ticket 40 — Data becomes a typed, backend-owned dataset browser and analysis workspace with verified symbol/range selection, bounded price analytics, transparent readiness, and a future analytical regime-overlay seam.
- Ticket 18 — Candidate selection is reduced to bounded deterministic development search plus a separate read-only Studio handoff artifact; advanced Sobol/plateau optimization is deferred.
