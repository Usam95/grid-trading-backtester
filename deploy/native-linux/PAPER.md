# Engineering Paper on Linux

This service runs the production public market reader and the local simulator.
Never give it an exchange credential or a managed identity. The deployment
target is Linux x86_64 with an administrator-maintained CPython 3.12 and
venv support. Host patch management and egress controls remain host duties.

## Build and installation

Build from a reviewed committed checkout. Supply the pure websockets wheel
named in uv.lock. Supply a separate reviewed policy with real numeric Linux
UIDs. Example placeholders below must be replaced with actual approved UIDs.
Each run ID is single use. Account operators control the whole run. Grid
operators can inspect, pause or stop their authorized grid only.

```json
{"schema":"paper-operators/v1","runs":{"pilot01":{"account_uids":[1000],"grid_uids":{"BTCUSDT":[1001]}}}}
```

```sh
python3.12 deploy/native-linux/paper_release.py build --repo . \
  --policy "$POLICY" --wheel "$WHEEL" --output "$ARCHIVE"
python3.12 deploy/native-linux/paper_release.py install --archive "$ARCHIVE" \
  --sha256 "$REVIEWED_DIGEST" --destination "$NEW_RELEASE" --python python3.12
```

Obtain the archive digest separately from the reviewed build. Use a fresh
destination under /opt/gridlab-paper/releases. Keep it root-owned, readable
and traversable by the service with no service write access. The installer
requires no network. It verifies all members, installs a venv without pip,
and rejects archive traversal and unexpected members. Never add dependencies
to the installed venv. Keep operator executables under a root-owned path.
Check the resolved interpreter and its shared libraries inside the service
sandbox. A venv symlink into /opt/gridlab fails with systemd 203/EXEC because
the Paper unit hides that tree. Use a separately maintained interpreter under
/opt/gridlab-paper or an accessible system installation. Keep the isolation
rule in place.

On an approved host use a dedicated non-login gridlab-paper account and
gridlab-paper-ops group. Limit group membership to approved operators. Keep
the service account separate from operator UIDs. Install the supplied unit
with a root-owned /opt/gridlab-paper/current link pointing to the verified
release. Check the effective systemd sandbox and deny all network paths
except DNS and public Binance HTTPS and market WebSocket routes at the host
boundary. Check that the metadata denial is effective on that host.
The unit owns a 0700 state directory and 0750 socket directory. The socket
is 0660. No HTTP control port is exposed. Boot never initiates a campaign.

Before an upgrade, stop all grids and verify frozen reconciliation. Stop
the unit, retain the previous release, and take a verified offline backup
of the complete state directory while all writers are stopped. Install
side by side, switch current atomically and start frozen. Verify status,
ledger identity, incidents, file permissions and capture availability.
To roll back, stop the unit, restore the previous link and verify the same
state frozen. If interrupted state is bound to another build, recover with
the matching release first. Do not edit command or grid databases. No schema
migration is authorized. Preserve failed installations for diagnosis.

## Operator commands

Run `python3 -I /opt/gridlab-paper/current/paper_cli.py` with an action and
`--run-id pilot01`. Use `status`, `health` or `incidents` with an optional
`--grid BTCUSDT`. Health reports source timestamps, calibrated ages during
the run and segment sealing. A sealed recording may still contain gaps.

Each mutation requires a fresh UUID in `--request-id` and an ISO UTC
`--expires-at` within five minutes. Replay the exact request to retrieve
its durable acknowledgement after disconnection. Never change its contents
under the same ID. The service derives the operator UID from the socket.

1. Request `preview --symbols BTCUSDT ETHUSDT --duration-seconds 90`.
   Inspect symbols, duration, grant and release identity before confirming.
2. Use `confirm --digest HEX` with the returned digest and a fresh request ID.
   The underlying market preview expires in three seconds. A stale preview
   must be replaced. A starting acknowledgement does not prove OPERATING.
3. Use `pause --grid BTCUSDT --reason "operator hold"`. Check each receipt
   and the durable paused projection. STOP remains available independently.
4. Use `stop --grid BTCUSDT --reason "grid close"` for one grid. Omit
   `--grid` for account STOP. Wait for frozen status and a closed outcome.
   Treat a failed outcome as an incident requiring frozen reconciliation.

## Rehearsal

Use a disposable rehearsal policy and fresh state with a non-root identity.
The probe accepts only a local simulation confirmation. Keep archives,
backups and recordings outside the release. The offline check copies a
finished five-symbol diagnostic and performs two frozen recoveries.

```sh
"$NEW_RELEASE/python/bin/python3" -I -B deploy/native-linux/rehearse_paper.py \
  "$NEW_RELEASE" "$FINISHED_PROBE"
"$NEW_RELEASE/python/bin/python3" -I -B deploy/native-linux/probe_paper_service.py \
  "$NEW_RELEASE" "$FRESH_STATE" "$RUN_ID" --confirm-local-paper --two
```

The live public probe uses socket pairs, a 90-second cap and an early
operator STOP. The offline listener check uses a real Unix socket with the
current test UID and temporary paths. Production UID and cgroup enforcement,
concurrent Testnet control and capacity must be demonstrated separately in 183.
