# Ticket 183 Linux rehearsal · 24 December 2026

## Scope and reproducibility

GridLab183 is a disposable Ubuntu 24.04 WSL distribution on x86_64.
All order and private-stream inputs here were fixtures. No exchange account,
Azure resource or subscription was used. The recorded controls are test
programs and must stay outside the deployment service units.

The installed application source was a64109be650f717a39db439df6279c7ec5fc1a54.
The Git inventory digest was fdcbc3d678b3ea6980b0769ddfdb4262ebef864ea67c8ce2897e3aaeb30ef246.
The Paper archive for UID 28183 was b64bf924463f8b3b3763c48fc87634cd2687696c687920b81eec198740cdbf6c.
Its single-use rehearsal policy SHA-256 was 20f2a7f4fb20f9fe7cd8de34ae1bc636f239de556918c20b37f0a53855ffd870.
The uv.lock SHA-256 was fa44a54e761e83590bfbb8eedde1b2b6eef0908b5b82e9d3167007a0d09b6173.
The harness and recorded tests were staged separately from this ticket.

Use [Paper installation](PAPER.md) and [Linux release verification](README.md)
before running drills. Verify the source inventory before extraction and against
the extracted tree. Keep the CPython 3.12.13 Paper interpreter separate from
the Testnet tree. The first linked venv failed with 203/EXEC as intended.
The installed Testnet environment used uv 0.11.16 and a locked non-editable
gridlab installation under /opt/gridlab/release. Build a separate .checks
environment with the same lock and --extra dev for pytest. The installed
runtime distributions returned no outstanding PyPI JSON advisories or yanked
files in the version-specific check on 24 December. This check covered numpy
2.4.6, pandas 3.0.3, pyarrow 25.0.0, websockets 16.1.1, six 1.17.0,
python-dateutil 2.9.0.post0 and tzdata 2026.3. Recheck before promotion.
It excludes CPython, the OS, transitive native libraries and test tooling.

Set up non-login gridlab-paper, gridlab-testnet, gridlab-recorder and
gridlab-observer users, each with a private 0700 /var/lib directory of the
same name. The gridlab-operator account owns its own private directory and
belongs to gridlab-paper-ops and gridlab-testnet-ops. The Testnet credential
probe uses a dummy 0400 test file at /etc/gridlab-testnet/credential under
a restricted parent. Never mount a real secret in this environment.
Use a root-owned 0700 /var/log/gridlab-host-matrix. Copy the reviewed
native-linux Python fixtures, combined modules, paper_cli.py and
gridlab/tests/test_testnet_executable_transport_rehearsal.py into root-owned
/opt/gridlab/fixtures/deploy/native-linux. Use LF shell scripts.

Run these commands only on that disposable systemd host as the administrator.

```sh
env -i PATH=/usr/bin:/bin python3 -IB deploy/native-linux/host_isolation.py
bash deploy/native-linux/host_matrix.sh
bash deploy/native-linux/host_controls.sh
```

The account and access checks passed. Both sockets rejected an unauthorized
peer with group access, including when it claimed UID 28183. Neither the
Paper nor recorder probe could open an IPv4 socket. The private network and AF_UNIX-only
drills cannot reach IMDS. The service cgroup files read 805306368 bytes
and 100000/100000 CPU. These are per-unit ceilings. They do not prove
a shared VM has sufficient headroom. The recorder workloads ran as the
respective runtime users. The separate recorder UID was an access probe.

## Measured recorder matrix

The 07:26:57 UTC batch used 500 synthetic fills per recorder in bursts of
25, 2 ms of injected delay inside each writer transaction, 800 ms export
outage, a five-second shared window and 100 ms sleep between backup sweeps.
Each row below represents one process. Paired processes shared the same
start and close deadlines. CPU and peak RSS are for the parent only.
Throughput includes close, compaction, verification and the crash drill.
Disk is final logical growth after compaction. Age measures local creation
to commit. Recovery times cover opening and verifying the killed writer's
sealed prefix and WAL, excluding process startup. Export records local queue
completion. The separate bundle test checks actual downloaded bytes.

| Mode | Writers | CPU s | RSS MiB | Disk MiB | Rows/s | Max export ms | Max age ms | Recovery ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Paper |1|0.21|158.15|0.28|66.20|957.17|27.48|2.63|
| Testnet |1|0.21|158.00|0.28|63.39|1001.35|20.99|3.62|
| Paired Paper |1|0.16|158.03|0.28|66.22|1064.40|73.16|1.19|
| Paired Testnet |1|0.16|158.23|0.28|65.89|1149.32|56.45|1.17|
| Paper |2|0.30|158.26|0.50|130.45|1077.76|30.06|1.75|
| Testnet |2|0.32|158.57|0.50|129.32|1083.44|28.77|1.22|
| Paired Paper |2|0.27|158.55|0.50|122.58|1080.60|46.03|1.34|
| Paired Testnet |2|0.26|158.64|0.50|122.25|1049.78|46.04|1.60|
| Paper |5|0.73|157.87|1.16|319.96|1142.47|46.64|1.46|
| Testnet |5|0.71|161.13|1.16|323.15|1196.79|65.54|2.00|
| Paired Paper |5|0.89|158.62|1.16|273.68|1364.42|68.48|12.08|
| Paired Testnet |5|0.80|159.89|1.16|274.06|1196.49|68.02|3.92|

All 16,000 rows matched verified capture bytes, journal payloads before
and after VACUUM and final SQLite snapshots. There were 845 online
snapshots with up to 125 rows of observed lag and 447.301 ms between
consecutive starts on one recorder. The injected crash left two committed
rows and one sealed record. The incomplete segment forbids resume.
Failure conditions include missed writer deadlines, incomplete export,
any payload or integrity mismatch and unsuccessful recovery verification.
No daily growth or exchange-stream coverage estimate follows from this test.

## Operator and recovery results

The restricted operator confirmed a real two-grid Paper session with
injected history, paused ETH, read health and stopped BTC. It confirmed the
recorded Testnet campaign through a peer-authenticated socket bound to the
campaign preview digest, run, budget, operator and expiration. No public
Paper feed worker ran in this drill. Global STOP c7aecce5-73f3-484f-bc87-464aa1bc2e29
reached both sessions. Paper signalled both grids. Testnet ended STOPPED
with account_stop, four recorded fills, one completed ETH cycle, zero
unresolved executions or unexplained differences, and no order authority.
A verified gzip restore matched allocation and balance records. Manual
STOP correctly did not qualify as a deadline pass.

The separate four-second deadline case reconciled with 102 recorded REST
calls. Manual STOP used 95. The injected cap was 128 calls, 32 synthetic
units each, with 2343 Paper and 480 recorder units, 6919 of 7000 total
and 15 of 15 connections. Oversize admission and exhaustion fail closed.
These are test ceilings, not approved exchange request weights. Renewal
requires new state and a fresh confirmation. The recorded pause overlay
only records intent. No authenticated Testnet pause or order was attempted.

A frozen Paper endpoint rejected STOP while the recorded Testnet endpoint
acknowledged it. The coordinator retained partial_failure. A separate
observer detected a missing Testnet socket, recovered alert
0207146a-6579-4d05-86a1-e000bef6e5f5 after distribution termination and
relaunch, and both services then reported frozen. The observer checked
peer liveness only. The WSL kernel boot ID stayed the same. This exercise
does not establish Azure host reboot or remote alert delivery.

On failure stop both scopes, read each durable outcome, reconcile all
unresolved work, preserve the original directories and verify the backup
against its independent identity. Restore to a new directory with no
dispatch authority. Use the previous verified side-by-side installation
only for a compatible schema, then verify frozen status and balances.
Block migration, promotion and restart on any mismatch. Off-host restore,
fencing, actual quota and network enforcement remain mandatory in Azure.
