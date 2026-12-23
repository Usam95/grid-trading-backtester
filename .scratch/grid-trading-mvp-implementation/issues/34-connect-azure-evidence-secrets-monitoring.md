# 34 — Connect Azure evidence, secrets and monitoring

**What to build:** Attach the accepted private-purpose ZRS Blob, Key Vault/managed-identity, off-VM recovery, monitoring, alerting, storage-growth, provider-recovery, and cost boundaries to the provisioned node while keeping Gateway, Paper, Testnet, and future live authority isolated.

**Blocked by:** Pilot requires 23, 29, 30, 33 pilot and 182. Formal acceptance requires 23, 29, 30 and formal 33.

**Status:** ready-for-agent

## Concurrent Azure collection scope

### Pilot milestone for 184

- [ ] Use 182’s publisher and downloader with private storage. Verify off-host checksums and frozen restore for each journal and a complete capture segment. Test independent heartbeat delivery, per-symbol continuity, backlog, disk reserve, archive lag and cost alerts without Studio.
- [ ] Verify the exact Testnet secret scope and denial for Paper, capture and export processes, including access via host identity. Test restricted CLI access from the approved operator source. An isolation failure blocks 184.
- [ ] Record actual release and host identifiers, storage and permission checks, alert receipt and recovery evidence here. Only this scoped milestone can unblock 184. Retain the full formal criteria below.

### Formal acceptance

- [ ] Blob and Key Vault data planes default-deny other networks and admit only the declared subnet/service-endpoint and exact RBAC identities.
- [ ] New evidence publishes Hot ZRS into private purpose boundaries with versioning, 30-day soft deletion, container protection, resource delete lock, and rule-governed Cool transition.
- [ ] Paper and Gateway cannot retrieve a Binance secret; the credentialed Testnet runtime resolves only its exact secret/version once at frozen startup and records only non-secret identity/fingerprint.
- [ ] Testnet and future live permissions are mutually exclusive and denial of every undeclared environment secret is executable evidence.
- [ ] Recoverable points, promotion evidence, active/fallback releases, incidents, holds, and retention/catalogue identities offload and restore with exact checksums.
- [ ] Application measurements and Azure monitoring expose health, protection, growth, resource use, dead-man, objective, and cost evidence without secret leakage or high-cardinality explosion.
- [ ] Growth warnings/review thresholds and EUR 35/EUR 50 cost actions are tested and cannot delete evidence or alter trading authority.
- [ ] Azure identity/storage compromise concentration, operator-source-IP change, and deferred-maintenance risks remain explicit in the acceptance report and runbooks.
