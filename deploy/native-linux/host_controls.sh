#!/usr/bin/env bash
# Explicitly offline drill. Only disposable fixture sockets may receive commands.
set -euo pipefail
umask 077
[[ $(id -u) == 0 ]]
f=/opt/gridlab/fixtures/deploy/native-linux
cd /opt/gridlab/release
stopboth(){ runuser -u gridlab-operator -- /opt/gridlab/release/.venv/bin/python -IB "$f/fixture_stop.py" --database /var/lib/gridlab-operator/stops.sqlite3 --request-id "$(cat /proc/sys/kernel/random/uuid)" --reason "isolated global stop" --expires-at "$(date -u -d "+80 seconds" +%FT%TZ)" --paper-run-id rehearsal --testnet-server-user gridlab-testnet "$@"; }
drill=gridlab-drill-$(date +%s); echo "$drill"
systemd-run --quiet  --wait --pipe --collect \
  -p PrivateNetwork=yes \
  -p InaccessiblePaths="/mnt/c /mnt/wsl /etc/gridlab-testnet" \
  -p NoNewPrivileges=yes \
  -p MemoryMax=768M \
  -p CPUQuota=100% \
  -p PrivateTmp=yes \
  -p ProtectSystem=strict  \
  -p User=gridlab-paper \
  -p Group=gridlab-paper-ops \
  -p StateDirectory=$drill \
  -p StateDirectoryMode=0700 \
  -p RuntimeDirectory=$drill \
  -p RuntimeDirectoryMode=0750 \
  -p RestrictAddressFamilies=AF_UNIX \
  -p RuntimeMaxSec=135 --unit="$drill" /opt/gridlab-paper/current/python/bin/python3 -IB "$f/fixture_paper_socket.py" >/root/$drill.log 2>&1 &
paper_pid=$!
sock=/run/$drill/operator.sock
for i in {1..15}; do if [[ -S $sock ]]; then break; fi; sleep 1; done
if [[ ! -S $sock ]]; then journalctl -u "$drill" -n 16; exit 1; fi
runuser -u gridlab-operator -- /opt/gridlab/release/.venv/bin/python -IB - "$f" "$sock" <<\EOF
import sys,uuid,datetime
sys.path.insert(0,sys.argv[1])
import paper_cli
paper_cli.SOCKET_PATH=sys.argv[2]
def req(action,**fields):
 if action in paper_cli.MUTATIONS:
  fields.update(request_id=str(uuid.uuid4()),expires_at=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=100)).isoformat())
 x=paper_cli.exchange(dict(action=action,run_id="rehearsal",**fields))
 print(action,x.get("ok"),x.get("phase"))
 assert x["ok"],x
 return x
p=req("preview",symbols=["BTCUSDT","ETHUSDT"],duration_seconds=180)
req("confirm",digest=p["digest"])
assert req("pause",grid="ETHUSDT",reason="isolated pause")["applied"]
assert req("health")["grids"]["ETHUSDT"]["paused"]
req("stop",grid="BTCUSDT",reason="one grid only")
EOF
paper_sock="$sock"

run=gridlab-replay-$(date +%s); echo "$run"
systemd-run --quiet --wait --pipe --collect \
  -p PrivateNetwork=yes \
  -p InaccessiblePaths="/mnt/c /mnt/wsl /etc/gridlab-testnet" \
  -p NoNewPrivileges=yes \
  -p MemoryMax=768M \
  -p CPUQuota=100% \
  -p PrivateTmp=yes \
  -p ProtectSystem=strict \
  -p User=gridlab-testnet \
  -p Group=gridlab-testnet-ops \
  -p WorkingDirectory=/opt/gridlab/release \
  -p StateDirectory=$run \
  -p StateDirectoryMode=0700 \
  -p RuntimeDirectory=$run \
  -p RuntimeDirectoryMode=0750 \
  -p RestrictAddressFamilies=AF_UNIX \
  -p RuntimeMaxSec=90 --unit="$run" /opt/gridlab/release/.checks/bin/python -IB "$f/fixture_campaign.py" --operator-stop >/root/$run.json 2>/root/$run.err &
w=$!; sock=/run/$run/operator.sock
for i in {1..120}; do if [[ -S $sock ]]; then break; fi; if ! kill -0 "$w" 2>/dev/null; then break; fi; sleep .2; done
if [[ ! -S $sock ]]; then tail -16 /root/$run.err; exit 1; fi
tn(){ runuser -u gridlab-operator -- /opt/gridlab/release/.venv/bin/python -IB "$f/recorded_operator.py" client "$@" --socket "$sock" --server-uid "$(id -u gridlab-testnet)" --run-id real-io-rehearsal; }; tn health >/root/$run-health.json; uuid(){ cat /proc/sys/kernel/random/uuid; }
preview=$(tn preview --request-id "$(uuid)" --expires-at "$(date -u -d "+20 seconds" +%FT%TZ)" --target start --reason "isolated transport fixture")
read -r id digest nonce < <(echo "$preview" | python3 -c "import json,sys; p=json.load(sys.stdin);print(p[\"preview_id\"],p[\"digest\"],p[\"nonce\"])")
tn confirm --request-id "$(uuid)" --preview-id "$id" --nonce="$nonce" --digest "$digest"
for i in {1..120}; do if [[ -S /run/$run/stop.sock ]]; then break; fi; if ! kill -0 "$w" 2>/dev/null; then break; fi; sleep .1; done
stopboth --paper-socket "$paper_sock" --testnet-socket "/run/$run/stop.sock" --testnet-run-id real-io-rehearsal || { tail -10 /root/$run.err; exit 1; }
wait "$w" || { tail -16 /root/$run.err; exit 1; }; tail -c 1000 /root/$run.json
wait "$paper_pid"
grep -Fx "All fixture grids signalled" /root/"$drill".log
