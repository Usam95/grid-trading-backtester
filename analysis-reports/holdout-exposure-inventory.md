# Historical holdout exposure inventory

Ticket 114 records metadata needed to prevent reuse of already inspected
historical ranges as unseen promotion evidence. This inventory makes no
profitability or qualification claim and does not designate a replacement
holdout.

| Historical consumer | Source interval, half-open UTC | Symbols | Classification |
| --- | --- | --- | --- |
| Tickets 49, 50, and 51 full-scale panel artifacts | `[2021-07-01, 2026-07-01)` | BTCEUR, ETHEUR, SOLEUR, XRPEUR, ADAEUR | Exposed |
| Ticket 112 separate archive-wide `evidence_and_audit` response | Exact source interval cannot be established from available metadata | Scope cannot be proven | Unknown |

The first row is preserved as 15 immutable exposure records in the initial
holdout-store snapshot. The old panel reports establish source system, symbol,
and the full-window research use. They do not prove a reusable raw source
dataset hash, so each baseline record labels that identity
`legacy-source-unverified`; this uncertainty cannot erase the known overlap.
The nominal final twelve months `[2025-07-01, 2026-07-01)` fall within that
exposed interval for all five symbols.

Ticket 112's bounded Search job reported `holdout_exposed=false`, while its
separate archive-wide audit response has incomplete range metadata. The Search
flag does not attest that separate response. The baseline snapshot records
this as an unresolved uncertainty. A later coverage entry must explicitly
name that consumer as resolved for the exact source lineage and interval;
generic completeness cannot erase it. No such reviewed entry exists for a real
future interval, so the store classifies it as `UNKNOWN`, never `UNSEEN`.

The store accepts an immutable, human-reviewed metadata coverage snapshot only
through its backend API. New snapshots must retain every prior exposure record
and coverage entry. Freeze construction binds the snapshot identity and
`UNSEEN` assessment to source lineage, dataset identity, symbol, interval,
derivation policy, and exact range. The existing Ticket 103 SQLite transaction
checks the active snapshot again before committing a holdout claim; an active
claim prevents a concurrent snapshot change. No holdout values are needed for
these decisions.
