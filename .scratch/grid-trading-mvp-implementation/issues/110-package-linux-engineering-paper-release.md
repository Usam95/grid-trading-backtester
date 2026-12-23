# 110 — Package Linux Engineering Paper release

**Type:** release engineering / Linux operations

**Blocked by:** 108 — Implement isolated ENGINEERING_PAPER runtime; 181 —
Run multi-symbol Engineering Paper with shared allocation.

**Status:** resolved

## Concurrent Azure collection scope

- [x] Ship a restricted operator CLI with the Paper service. Derive operator identity from authenticated OS credentials, enforce per-run and grid authorization, and use the durable command contract for preview, explicit confirmation, idempotency, expiry, pause and STOP. Expose read-only status, incidents, freshness and capture health. Test unauthorized access, replay, restart and independent STOP before handing off to 183.
- [x] Deliver an immutable offline package with locked dependencies, target inventory, configuration, schema versions, archive digest, relevant tests and security scan evidence. Verify it independently on Linux and reject incompatible state before activation. Ticket 183 verifies combined release integrity and recovery. Full release qualification remains with 32.

Package the 181 multi-symbol composition with an immutable release identity and isolated service account, state, limits and recorder interface. Exercise frozen recovery and rollback using multiple active grid journals. Deliver the release inventory and independently startable service to 183.

## Merged implementation reconciliation — 2026-12-22

**Available on or alongside main at `09944c24`.** Main provides native Linux Testnet service templates, release inventory verification, health and SQLite backup utilities, and a supervision rehearsal under `deploy/native-linux/`.

**Remaining acceptance work.** Build a separate credential-free Paper artifact and service, with no executable venue-order transport or signing capability. Replace the local launcher’s clean-Git dependency for packaged operation with verified release identity. Bind configuration and migrations, isolate writable state and resources, and verify offline install, upgrade, rollback and frozen recovery on Linux.

## Objective

Produce a reproducible Linux package and service definition for the local
Engineering Paper runtime, preserving profile/config/release identity,
least-privilege execution, bounded resources, and restart-to-frozen behavior.

## Acceptance criteria

- [x] Release artifacts bind source, dependencies, build, profile schema,
      runtime schema, configuration, and migration identities.
- [x] The runtime uses a dedicated non-root OS identity, isolated writable
      state, restrictive file permissions, bounded service resources, and
      explicit read-only market-data network access.
- [x] Service start/restart does not automatically start/resume a run; recovery
      begins frozen and reports readiness/identity mismatches.
- [x] No production/Testnet credentials, signing capability, or executable
      venue-order transport is packaged.
- [x] Offline install/upgrade/rollback/recovery checks are reproducible and
      leave authoritative state intact; no Azure host is used.
- [x] Release acceptance distinguishes build/package tests from any separately
      authorized continuous operation.

## Non-goals

- Provisioning or operating an Azure VM.
- Changing formal Ticket 32 release/migration acceptance.
- Starting Engineering Paper automatically or claiming qualification.

## Implementation record

Record exact artifact/build identities, Linux environment, commands, results,
permission/resource inspection, warnings, and scope limitations before
resolution.

## Answer — Bounded Linux release

The [operator and installation guide](../../../deploy/native-linux/PAPER.md)
describes the package, scoped commands, failure policy and rollback.
The reviewed test archive at 05fe1fe1 used a temporary rehearsal-only UID
policy. Its SHA-256 was
`14cdfa0d30f84fc9f0f935fe9567cae3169ef27af727e209296d31c9027ceb2f`.
Build identity was
`sha256:996e5971bf5986d4deb65ef46977b88b9dd6fc17280a0de562a1ba463f7b7266`.
The release verifies 147 members, 92 source inputs, uv.lock, the configuration,
preview schema and empty migration set. Rebuild with approved operator
UIDs for a deployment. No credentials were used.

Linux rehearsal ran in a private WSL2 Ubuntu 24.04.5 directory on x86_64,
Python 3.12.3, SQLite 3.45.1, systemd 255. Tests used UID 65534 under
setpriv with cleared groups and no new privileges. No OS users or system
units were installed. A relocated copy of the service unit passed
systemd-analyze verify with the release path substituted. The unit
specifies gridlab-paper, state 0700, socket 0660, one CPU, 1 GiB and
64 tasks. Effective enforcement on the dedicated deployment host belongs
to 183. The release occupied 4.2 MiB excluding the host Python installation.

The Linux installer verified the pinned archive before installation.
A real Unix listener and CLI exchange passed two frozen startups, UID
checks and an unauthorized run refusal. Side-by-side frozen listener
upgrade and rollback between 96e5727b and 05fe1fe1 passed with the same
operator state. The offline rehearsal restored copies of five previously
active Paper journals twice and recovered 500 USDT each time. The release
check rejected unexpected bytecode produced by an early probe harness.
The corrected harness and read-only installation left zero pyc files.

The bounded public BTC and ETH probe used socket pairs. Both grids reached
OPERATING with quote ages 339 and 347 ms. BTC PAUSE was durable. BTC STOP
left ETH operating, then account STOP closed the run and sealed both
recordings. No orders were generated during this control probe. The first
single-grid probe exposed a host-clock mismatch in reporting, corrected
by using calibrated market time and returning timestamps alone when frozen.

Focused pytest sets overlap. There were 32 passes and one Windows socket
skip across release, service, codec, capture and worker checks, five CLI
passes, one source isolation pass, eight final unit and archive checks,
four service passes and a separate incompatible-state refusal. Linux
exercised SO_PEERCRED directly. Ruff passed. The staged-source scan found
no venue adapter, signing or executable Testnet transport modules. The
pinned pure websockets wheel matched the lock and its PyPI version record
listed no advisory IDs at inspection. These limited checks do not qualify
host patching, combined operation, sustained collection or Ticket 32.
