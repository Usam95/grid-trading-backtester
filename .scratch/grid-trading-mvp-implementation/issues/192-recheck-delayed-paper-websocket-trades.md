# 192 — Recheck delayed Paper WebSocket trades against REST

Type: runtime correctness / Paper market reconciliation
Status: claimed
Label: ready-for-agent
Blocked by: None

## Observed failure

The local BTCUSDT Paper run failed with
`AGGREGATE_RECONCILIATION_UNRECOVERABLE`: aggregate trade 4182138596 was older
than the retained REST overlap. REST had already advanced the canonical
reconciliation cursor, and the bounded 1001-row REST evidence window no longer
contained the delayed WebSocket copy needed to verify that source identity.
The two records may still be identical; dropping the failure would weaken
cross-source integrity, while increasing the retained window does not provide a
bounded guarantee for arbitrary receive lag.

## Acceptance criteria

- [ ] A fresh WebSocket trade at or behind the committed REST cursor whose REST
  observation has left the retained window becomes bounded pending verification,
  not an immediate unrecoverable failure.
- [ ] The REST poller requests an inclusive exact-ID page for pending delayed
  trades using its existing request-weight and response bounds.
- [ ] Matching REST evidence clears the delayed pending item without rewinding
  the committed cursor or emitting the already reconciled trade again.
- [ ] Missing or conflicting exact-ID REST evidence remains fail-closed, and
  normal freshness, timeout, pending-count, and REST weight limits remain in
  force.
- [ ] Regression coverage proves recovery after the delayed trade has been
  evicted from the normal retained REST overlap, as well as conflict and
  unavailable-evidence behavior.
- [ ] The focused Binance public connector tests and a local Paper shakedown
  pass with no reconciliation incident.

## Boundaries

- Do not rewind the committed REST cursor or replay a reconciled row twice.
- Do not increase the fixed retained REST window, pending-event bound, or REST
  response size.
- Do not relax aggregate event age, receive age, freshness, or fail-closed
  reconciliation policy.
- Do not change Azure resources or deployment state.
- Keep failed local run cleanup scoped to the exact run and preserve compact
  summaries.

