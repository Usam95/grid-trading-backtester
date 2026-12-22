# 33 — Provision the secure minimal Azure node

**What to build:** Define and provision the minimal single-node Azure compute/network/service boundary through reviewed Bicep and local wrappers: B1ms-first Linux, E6 state disk, static outbound identity, source-restricted SSH tunnel, loopback services, separate least-privilege service users, bounded supervision, and frozen startup.

**Blocked by:** Pilot requires 111 G, 183 and separately recorded 111 H provisioning approval. Formal provisioning requires 32.

**Status:** ready-for-agent

## Concurrent Azure collection scope

### Pilot milestone for 34 and 184

- [ ] Match the approved preview to the actual region, SKU, cost, network, persistent storage, no-swap limits, identities and teardown plan. Record explicit approval for any changed SKU or cost before apply.
- [ ] Independently verify the 183 artifacts and install offline under separate least-privilege users. Restrict SSH to the named operator source and dedicated key. Permit only authorized commands, expose no public service ports, verify state mounts and writer locks, and boot frozen. Keep Studio and its gateway outside the CLI-only deployment.
- [ ] Record the release digests, host identity, checks, maintenance risks and rollback evidence here. Mark only this milestone accepted for 34. Do not close the formal ticket on pilot results.

### Formal provisioning after 32

- [ ] A non-mutating preview identifies the exact Germany West Central resources, configuration, identities, costs, and unresolved provider results before apply.
- [ ] The node starts as the accepted B1ms/no-swap profile with E6 LRS state, static Standard IPv4, measured host headroom, and an explicit resize path rather than weakened requirements.
- [ ] NSG rules admit SSH only from the declared operator source and expose no application, database, health, metrics, or runtime port publicly.
- [ ] Studio reaches the loopback/private gateway only through the dedicated project SSH key and tunnel.
- [ ] Gateway, Paper, and Testnet services run under distinct users with explicit writable paths, locks, CPU/memory/process/file/restart/shutdown, and network/credential boundaries.
- [ ] The qualified bundle uploads through SSH, verifies, installs side by side, and every service starts frozen without a VM reboot or automatic trading resume.
- [ ] The VM has no GitHub credential, public dependency/build workflow, historical-research job, or undeclared administrative service.
- [ ] The deferred-maintenance security exception is visible and cannot be represented as a maintained or fully patched host.
