# Native Linux Spot Testnet operations

These templates grant no trading authority. Only the local observer starts at boot.
A campaign is manual, runs once and requires the application's independent preview
confirmation. Never launch while another host or process controls this simulated
account. A local file lock cannot fence a second VM. Keep the previous host stopped
and isolate its network before failover. No production secrets, endpoints or funds.

## Install on an approved VM

Use a dedicated non-login system user and group named `gridlab`. Restrict sudo and
socket access to approved operators. Keep the release and configuration root-owned
and read-only to the service. Put `/var/lib/gridlab` on an encrypted persistent local
Linux filesystem with working SQLite locks, durable flushes and adequate capacity.
Do not place it on an ephemeral OS disk or a shared mount. Mount it before starting
either unit. Configure a dedicated `var-lib-gridlab.mount` by stable device UUID,
separate from both the OS filesystem and the parent directory's filesystem.
Both services depend on this mount, assert its presence and refuse startup if
the filesystem identifier differs from the administrator's pinned value.
Keep this absolute HOME across all releases, operator commands and
recovery. All local account locks and markers live under
`/var/lib/gridlab/.local/state/GridLab/binance-spot-testnet`.

From the reviewed repository as a build operator, choose the exact approved SHA.
Use a trusted copy of `release_inventory.py` to prepare a source archive outside
the checkout. Keep the emitted inventory SHA-256 in a separate trusted record.
Check the archive before extraction. Check the pristine extracted tree again
before adding REVISION or installing dependencies.

```sh
python3 -B deploy/native-linux/release_inventory.py create . "$APPROVED_SHA" "$ARCHIVE" "$INVENTORY"
python3 -B deploy/native-linux/release_inventory.py verify "$TRUSTED_DIGEST" "$ARCHIVE" "$INVENTORY"
mkdir "$RELEASE"
tar -xf "$ARCHIVE" -C "$RELEASE"
python3 -B deploy/native-linux/release_inventory.py verify "$TRUSTED_DIGEST" "$ARCHIVE" "$INVENTORY" --tree "$RELEASE"
```

These checks bind filenames and contents to the reviewed source only. Protect
the extraction directory from concurrent writers, review permissions and
verify binary dependencies independently. For a build from a verified archive,
use that release directory and omit the second extraction in the example below.

Use authenticated packages, verify the pinned uv 0.11.16 distribution and CPython
3.12.13, retain their digests, and scan the resolved dependency set against current
advisories before deployment. Build in the final release directory on Linux.

```sh
set -eu
rev=$(git rev-parse --verify "$APPROVED_SHA^{commit}")
release=/opt/gridlab/releases/$rev
mkdir "$release"
git archive "$rev" | tar -x -C "$release"
cd "$release"
printf '%s\n' "$rev" > REVISION
sha256sum uv.lock
uv sync --locked --no-dev --no-editable --package gridlab --python 3.12.13
.venv/bin/python -IB -c 'from websockets.sync.client import connect; import gridlab.runtime.testnet_campaign_application, gridlab.runtime.replay_bundle'
.venv/bin/python -B deploy/native-linux/rehearse.py
```

Record the SHA, lock digest, package versions, UTC build time and architecture.
Reject an unknown or changed lock. Promote the reviewed tree read-only, with
`/opt/gridlab/current` pointing to it. Do not copy a Windows virtual environment.
As administrator, provision the persistent mount first, then prepare directories.

```sh
install -d -o gridlab -g gridlab -m 0700 /var/lib/gridlab /var/lib/gridlab/runs
install -d -o root -g gridlab -m 0750 /etc/gridlab
install -d -o root -g root -m 0700 /etc/gridlab/private
cd /opt/gridlab/current/deploy/native-linux
install -o root -g root -m 0644 gridlab-*.service /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/gridlab-{observer,campaign}.service
```

Before preparing state or enabling services, verify the mounted device, UUID,
encryption and custody of the existing account state against the independent
deployment record. On that verified host, record the decimal filesystem ID with
`/opt/gridlab/current/.venv/bin/python -IB -c 'import os; print(os.statvfs("/var/lib/gridlab").f_fsid)'`.
Use a root-owned 0640 `/etc/gridlab/observer.env` with two lines,
`RUN_ID=review-001` and `GRIDLAB_VOLUME_FSID=<verified decimal ID>`. Both units
read this file. Never derive the expected ID automatically during startup.
An absent, zero or mismatched ID requires investigation while frozen. The ID
guards against mount mistakes and cannot distinguish a cloned filesystem.
Rehearse missing and incorrect mounts on an isolated host, never on a running
campaign. A lost mount requires fencing and authenticated recovery even if
systemd stops both services.

Use a new lowercase identifier for every launch. The observer
works before the run exists. Use systemd on a host with synchronized UTC and
systemd-timesyncd. Check `timedatectl show -p NTPSynchronized`, UTC offset, disk
mount and free space. The campaign requires the timesyncd synchronization marker.
Keep authenticated clock and exchange checks enabled. Stop on timestamp rejection.
Alternative time services need an equivalent reviewed synchronization check.

```sh
systemctl daemon-reload
systemctl enable --now gridlab-observer.service
sudo -u gridlab curl --unix-socket /run/gridlab-observer/status.sock http://localhost/health
```

## Observe and alert

The socket is local and protected by a private runtime directory. No TCP listener
or credential access is required. GET `/health` checks observer availability and
free space. GET `/ready` returns 503 for absent, stale, refused or terminal run
evidence. A 200 describes recent display evidence only. GET `/metrics` returns
allowlisted JSON including database size and available disk. No endpoint can
authorize placement. The observer writes JSON every 30 seconds to journald.

Deploy the observer and campaign monitor from the same reviewed revision.
Readiness requires matching campaign, generation, manifest and source revision,
the exact shared and per-symbol scopes, an unexpired sample within 1.25 seconds,
and matching start and deadline timestamps. A shorter source lifetime wins.
The observer opens the live campaign database in read-only mode to check its
session, grid bindings, STOP requests, settlement conflicts and outstanding holds.
Before returning ready it checks a new SQLite snapshot after rereading the JSON
files and checks sample expiry again. A later STOP can supersede that snapshot.
Keep SQLite sidecars visible. Missing tables, unreadable evidence, legacy reports,
or a publication changing during the check return 503. Investigate sustained
failures without disabling locks or granting write access to the observer.
Terminal financial status separately checks ledger identity, consistency,
unresolved evidence, account STOP and exact native differences.
After failure it retries after 15 seconds, limited to four starts per five minutes.
Investigate before resetting a failed unit.

Alert on missing heartbeats, active readiness loss, private disconnect, unavailable
account evidence, any write failure, reconciliation hold, terminal financial
failure, unknown inventory, unexpected exit or exhausted restart budget. Compare
the signed account result with every allocation, fill, fee, reservation and paired
rung SELL. A monitor summary alone cannot qualify a run. Use the canonical terminal
review and all checkpoints. On discrepancies freeze advancement and request STOP.
Track memory and CPU with `systemctl show gridlab-campaign -p MemoryCurrent -p CPUUsageNSec`.
Monitor WAL, backup and report growth separately with `du` and `df`. Alert before
free space reaches the greater of 1 GiB and twice the projected run plus backup
growth. STOP before storage is exhausted. Keep the journal bounded using the VM's
reviewed journald size and retention limits, verify rotation with
`journalctl --disk-usage`, and archive audit records to protected storage.
Never rotate SQLite files or delete campaign evidence to recover capacity.

## Campaign controls

Only after separate operational approval, install a root-owned 0640
`/etc/gridlab/campaign.env` with exactly `ENVIRONMENT=binance-spot-testnet`,
`REVISION=<full reviewed SHA>` and `STAGE=<approved stage>` on separate lines.
The wrapper supports t05, t06, t07, t07auto, t07auto2, t07auto3 and t07final.
The dual-symbol t07final stage requires a verified t07auto5 predecessor, retained
inventory reconciliation and manual preview confirmation with automatic adaptation.
The wrapper cannot retry historical campaigns, import account authority or start
a successor to an already completed t07final run. Keep the R6 account stopped.
The Linux service uses the default DELETE journal. Its runtime still restricts
the optional campaign WAL profile to qualified Windows storage. Measure the
target journal separately before any deployment decision.

Install the matching reviewed Testnet
manifest as `/etc/gridlab/manifest.json`. Preserve the required qualified predecessor
chain and protected holdings. Do not synthesize markers. Rotate credentials only
after clean closeout. Provision `/etc/gridlab/private/testnet` through the approved
secret manager, root-only 0600, in the engine's Testnet credential file format.
systemd passes it through LoadCredential. Never put values in command arguments,
environment files, shell history, reports or logs. Isolate outbound traffic to the
approved Testnet services and infrastructure dependencies. Restrict key permissions
to the minimum required. Verify credential access and redaction on the target VM.

Restart the observer after changing RUN_ID. With approval, start
`gridlab-campaign.service` manually. There is no boot or restart policy for trading.
Inspect `preview.json`, identity, approved symbol, allocation, limits and expiration.
From a restricted gridlab shell with HOME set as above, use the installed CLI.
The following commands are independent operator actions. Never automate START.

```sh
python=/opt/gridlab/current/.venv/bin/python
cli=gridlab.runtime.testnet_campaign_application
run=/var/lib/gridlab/runs/$RUN_ID
"$python" -IB -m "$cli" status --directory "$run"
"$python" -IB -m "$cli" start --directory "$run" --preview-digest "$REVIEWED_DIGEST" --operator "$OPERATOR"
```

The command above confirms a fixed preview. For an explicitly approved adaptive
T07 run, include `--automatic-adaptation` in that same single START command
after reviewing the successor policy. Never issue a second START. The three
`t07auto` stages require this flag, the protected ETH manifest and its referenced
profile. Each stage requires its own latest qualified predecessor on the same
account. The first requires t07btc3, the second requires a flat zero-fill t07auto
and the third requires the fully reconciled two-cycle t07auto2. No stage may
reuse a historical authorization or renew an interrupted placement session.

Request account STOP with `"$python" -IB -m "$cli" stop --directory "$run"`.
The service also translates SIGTERM to durable STOP when the database exists.
The fallback is SIGINT. Verify no open orders, no unresolved sends, reconciled
balances and terminal STOPPED status. The 180-second manager timeout is a last
resort. A timeout, forced kill, unclean reboot or missing authenticated evidence
requires frozen recovery. If control fails, prevent new dispatch, use approved
Testnet account controls to cancel outstanding orders, retain all evidence and
reconcile late executions. Do not assume process exit cancelled orders.

## Backup, restore and rollback

1. Stop the owner and confirm no writer or overlapping host. Retain the complete
   original state tree, including every authority marker, predecessor directory,
   checkpoint, ledger, event and SQLite sidecar. Take a consistent encrypted
   volume snapshot. A database-only backup cannot reconstruct the account.
2. Keep offline backups in a private separate filesystem. As the restricted user,
   use a new name each time. Retain the returned digest in a separately protected
   signed inventory with SHA, schema, run, UTC and snapshot identity.

```sh
ops=/opt/gridlab/current/deploy/native-linux/operations.py
"$python" -IB "$ops" backup "$run/campaign.sqlite3" "$vault/$RUN_ID.db"
"$python" -IB "$ops" restore "$vault/$RUN_ID.db" "$isolated/new.sqlite3" "$TRUSTED_SHA256"
```

3. Restore only to an empty isolated location. Quarantine partial outputs on any
   error. Validate integrity, foreign keys, schema compatibility and exact ledger
   fingerprints. Rehearse upgrades on the clone and fail closed on unknown schema.
   The utility creates a standalone copy in DELETE journal mode. Before promotion
   validate WAL enablement, local locks and synchronous durability on the clone.
   Preserve the full snapshot for rollback and keep the original paths intact.
4. After a crash, fence the prior host and inspect the same persistent HOME and
   database with its WAL. Never delete or reset the active marker. Under explicit
   approval use the application's `reconcile --directory ... --credential-file ...`
   path with the same protected credential delivery and sole ownership. This may
   cancel orders. Recheck signed balances, open orders, fills, fees, protected
   holdings, all reservations and late executions before any new approval.
5. Roll back only while frozen. Repoint the release symlink to a verified compatible
   release, restore its corresponding unit files, verify units, reload and start
   the observer only. Never replay a stale snapshot against an active account.
   Keep the service frozen when migration, provenance or financial checks fail.

## Rehearsal scope

At integration base `58ec0c3`, WSL VWG-22.04 with Python 3.10.12 exercised the
standalone helpers on disposable Linux files. The engine requires Python 3.11+.
The rehearsal covers WAL, concurrent reads, locking, a killed writer, exact fixture
amounts, digest refusal, restore, simulated SQLITE_FULL, local HTTP endpoints,
duplicate observer refusal, abrupt termination, restart and SIGTERM. A stand-in
child records the supervisor STOP. No venue, secrets or service installation were
used. systemd 249 verified temporary 0644 unit copies with the Python executable
changed to the available system interpreter. Original paths require the installed
virtual environment. Actual boot, manager backoff, timeout escalation, VM storage,
credentials, signed exchange reconciliation, migration, log rotation, package
security and alert delivery still require deployment verification.
