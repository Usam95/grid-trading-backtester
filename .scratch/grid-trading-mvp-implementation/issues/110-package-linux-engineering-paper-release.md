# 110 — Package Linux Engineering Paper release

**Type:** release engineering / Linux operations

**Blocked by:** 108 — Implement isolated ENGINEERING_PAPER runtime; 181 —
Run multi-symbol Engineering Paper with shared allocation.

**Status:** claimed

## Concurrent Azure collection scope

- [ ] Ship a restricted operator CLI with the Paper service. Derive operator identity from authenticated OS credentials, enforce per-run and grid authorization, and use the durable command contract for preview, explicit confirmation, idempotency, expiry, pause and STOP. Expose read-only status, incidents, freshness and capture health. Test unauthorized access, replay, restart and independent STOP before handing off to 183.
- [ ] Deliver an immutable offline package with locked dependencies, target inventory, configuration, schema versions, archive digest, relevant tests and security scan evidence. Verify it independently on Linux and reject incompatible state before activation. Ticket 183 verifies combined release integrity and recovery. Full release qualification remains with 32.

Package the 181 multi-symbol composition with an immutable release identity and isolated service account, state, limits and recorder interface. Exercise frozen recovery and rollback using multiple active grid journals. Deliver the release inventory and independently startable service to 183.

## Merged implementation reconciliation — 2026-12-22

**Available on or alongside main at `09944c24`.** Main provides native Linux Testnet service templates, release inventory verification, health and SQLite backup utilities, and a supervision rehearsal under `deploy/native-linux/`.

**Remaining acceptance work.** Build a separate credential-free Paper artifact and service, with no executable venue-order transport or signing capability. Replace the local launcher’s clean-Git dependency for packaged operation with verified release identity. Bind configuration and migrations, isolate writable state and resources, and verify offline install, upgrade, rollback and frozen recovery on Linux.

## Objective

Produce a reproducible Linux package and service definition for the local
Engineering Paper runtime, preserving profile/config/release identity,
least-privilege execution, bounded resources, and restart-to-frozen behavior.

## Acceptance criteria

- [ ] Release artifacts bind source, dependencies, build, profile schema,
      runtime schema, configuration, and migration identities.
- [ ] The runtime uses a dedicated non-root OS identity, isolated writable
      state, restrictive file permissions, bounded service resources, and
      explicit read-only market-data network access.
- [ ] Service start/restart does not automatically start/resume a run; recovery
      begins frozen and reports readiness/identity mismatches.
- [ ] No production/Testnet credentials, signing capability, or executable
      venue-order transport is packaged.
- [ ] Offline install/upgrade/rollback/recovery checks are reproducible and
      leave authoritative state intact; no Azure host is used.
- [ ] Release acceptance distinguishes build/package tests from any separately
      authorized continuous operation.

## Non-goals

- Provisioning or operating an Azure VM.
- Changing formal Ticket 32 release/migration acceptance.
- Starting Engineering Paper automatically or claiming qualification.

## Implementation record

Record exact artifact/build identities, Linux environment, commands, results,
permission/resource inspection, warnings, and scope limitations before
resolution.
