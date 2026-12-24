#!/usr/bin/env bash
# Disposable, injected recorder matrix. This script never deletes units or files.
set -Eeuo pipefail
umask 077

PYTHON=/opt/gridlab/release/.venv/bin/python
WORKLOAD=/opt/gridlab/fixtures/deploy/native-linux/host_workload.py
FIXTURE_ROOT=/opt/gridlab/fixtures
REPORT_DIR=/var/log/gridlab-host-matrix
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
REPORT="$REPORT_DIR/$STAMP.log"

if [[ $(id -u) -ne 0 ]]; then
  echo "run as root so systemd can launch the two isolated fixture users" >&2
  exit 2
fi
for path in "$PYTHON" "$WORKLOAD" "$REPORT_DIR"; do
  [[ -e "$path" ]] || { echo "required pre-existing path missing: $path" >&2; exit 2; }
done
[[ -x "$PYTHON" && -f "$WORKLOAD" && -d "$REPORT_DIR" ]] || {
  echo "python, workload, or report directory has the wrong type" >&2; exit 2;
}
[[ ! -L "$REPORT_DIR" && $(stat -c %u "$REPORT_DIR") -eq 0 ]] || {
  echo "report directory must be a root-owned real directory" >&2; exit 2;
}
report_mode=$(stat -c %a "$REPORT_DIR")
(( (8#$report_mode & 077) == 0 )) || {
  echo "report directory must not grant group or other access" >&2; exit 2;
}
command -v systemd-run >/dev/null
getent passwd gridlab-paper >/dev/null
getent passwd gridlab-testnet >/dev/null
[[ -d /var/lib/gridlab-paper && -d /var/lib/gridlab-testnet ]] || {
  echo "pre-provision both private runtime state directories first" >&2; exit 2;
}
for blocked_path in /mnt/c /mnt/wsl /etc/gridlab-testnet; do
  [[ -e "$blocked_path" ]] || { echo "required inaccessible path missing: $blocked_path" >&2; exit 2; }
done
for mode in paper testnet; do
  state="/var/lib/gridlab-$mode"
  expected_uid=$(id -u "gridlab-$mode")
  [[ ! -L "$state" && $(stat -c %u "$state") -eq "$expected_uid" ]] || {
    echo "$state must be a real directory owned by gridlab-$mode" >&2; exit 2;
  }
  state_mode=$(stat -c %a "$state")
  (( (8#$state_mode & 077) == 0 )) || {
    echo "$state must be private to gridlab-$mode" >&2; exit 2;
  }
done

set -o noclobber
exec 3>"$REPORT"
set +o noclobber
printf 'GridLab183 synthetic host matrix; evidence_class=injected-local; qualification=false\n' >&3
printf 'started_utc=%s\n' "$STAMP" >&3

validate_result() {
  local output=$1 mode=$2 recorders=$3 start_utc=$4 close_utc=$5
  "$PYTHON" -IB -c '
import json, sys
p, mode, n, start, close = sys.argv[1:]
n = int(n)
data = json.load(open(p, encoding="utf-8"))
assert data["kind"] == "gridlab183-offline-fixture-workload"
assert data["evidence_class"] == "injected-local" and data["qualification"] is False
assert data["mode"] == mode and data["recorders"] == n
assert data["records_per_recorder"] == 500
assert data["synthetic_fill_rows"] == data["sqlite_rows"] == n * 500
assert data["start_utc"].startswith(start[:19]) and data["close_utc"].startswith(close[:19])
assert data["export"]["exported_rows"] == n * 500 and data["export"]["resumed"] is True
assert data["sqlite_integrity"] == ["ok"] * n
assert data["kill_recovery"]["recovery_evidence_verified"] is True
assert len(data["backup_snapshots"]) > 0
print("validated rows=%d recovery=true backup_snapshots=%d" %
      (data["synthetic_fill_rows"], len(data["backup_snapshots"])))
' "$output" "$mode" "$recorders" "$start_utc" "$close_utc"
}

run_measurement() {
  local scenario=$1 recorders=$2 modes=$3
  local start_utc close_utc mode uid group state workdir unit log
  local units=() modes_array=()
  local pids=()
  IFS=',' read -r -a modes_array <<< "$modes"
  read -r start_utc close_utc <<< "$($PYTHON -IB -c 'from datetime import datetime, timedelta, timezone; now = datetime.now(timezone.utc); print((now + timedelta(seconds=9)).isoformat(), (now + timedelta(seconds=14)).isoformat())')"
  printf '\nmeasurement=%s recorders=%s modes=%s start=%s close=%s\n' \
    "$scenario" "$recorders" "$modes" "$start_utc" "$close_utc" >&3

  for mode in "${modes_array[@]}"; do
    uid="gridlab-$mode"
    group=$(id -gn "$uid")
    state="/var/lib/gridlab-$mode"
    workdir="$state/host-matrix-$STAMP-$scenario-$mode"
    unit="gridlab183-$STAMP-$scenario-$mode"
    log="$REPORT_DIR/$unit.json"
    [[ ! -e "$workdir" && ! -e "$log" ]] || {
      echo "refusing to reuse prior measurement path for $unit" >&2; return 1;
    }
    units+=("$unit:$mode:$log")
    systemd-run --quiet --wait --collect --pipe --unit="$unit" \
      --property="Type=exec" \
      --property="User=$uid" --property="Group=$group" \
      --property="WorkingDirectory=$FIXTURE_ROOT" \
      --property="Environment=HOME=$state TZ=UTC LANG=C.UTF-8" \
      --property="UMask=0077" --property="NoNewPrivileges=yes" \
      --property="ProtectSystem=strict" --property="ProtectHome=yes" \
      --property="PrivateTmp=yes" --property="PrivateDevices=yes" \
      --property="PrivateNetwork=yes" --property="RestrictAddressFamilies=AF_UNIX" \
      --property="CapabilityBoundingSet=" --property="AmbientCapabilities=" \
      --property="RestrictSUIDSGID=yes" \
      --property="MemoryMax=768M" --property="CPUQuota=100%" \
      --property="TasksMax=64" --property="LimitNOFILE=1024" \
      --property="RuntimeMaxSec=120" \
      --property="ReadWritePaths=$state" \
      --property="InaccessiblePaths=/mnt/c /mnt/wsl /etc/gridlab-testnet" \
      "$PYTHON" -IB "$WORKLOAD" --mode "$mode" --workdir "$workdir" \
      --recorders "$recorders" --start-utc "$start_utc" --close-utc "$close_utc" \
      --records-per-recorder 500 --burst 25 --export-outage-ms 800 --backup-interval-ms 100 \
      > "$log" 2>&1 &
    pids+=("$!")
  done

  local index=0 item pid
  for item in "${units[@]}"; do
    IFS=: read -r unit mode log <<< "$item"
    pid=${pids[$index]}
    index=$((index + 1))
    if ! wait "$pid"; then
      printf 'unit=%s result=failed output=%s\n' "$unit" "$log" >&3
      cat "$log" >&3
      echo "measurement unit failed: $unit" >&2
      return 1
    fi
    printf 'unit=%s result=success\n' "$unit" >&3
    validate_result "$log" "$mode" "$recorders" "$start_utc" "$close_utc" >&3
    printf 'validated_output=%s\n' "$log" >&3
  done
}

MEASUREMENTS=0
for count in 1 2 5; do
  run_measurement "paper-$count" "$count" paper
  MEASUREMENTS=$((MEASUREMENTS + 1))
done
for count in 1 2 5; do
  run_measurement "testnet-$count" "$count" testnet
  MEASUREMENTS=$((MEASUREMENTS + 1))
done
for count in 1 2 5; do
  run_measurement "paired-$count" "$count" paper,testnet
  MEASUREMENTS=$((MEASUREMENTS + 1))
done
[[ "$MEASUREMENTS" -eq 9 ]] || { echo "matrix did not complete nine measurements" >&2; exit 1; }

printf '\ncompleted_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >&3
printf 'report=%s\n' "$REPORT"
