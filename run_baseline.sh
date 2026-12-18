#!/usr/bin/env bash
# Baseline: 1 Master + 4 Executors with skews -35, +20, -15, +45 ms.
set -u
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
mkdir -p logs
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

"$PY" server.py --accept-ms 5 --csv-out logs/baseline.csv &
server=$!; pids+=("$server")
sleep 0.5
id=1
for skew in -35 20 -15 45; do
    "$PY" client.py --client-id "$id" --skew-ms "$skew" ${CDDAP_CLIENT_ARGS:-} &
    pids+=("$!"); id=$((id+1))
done
wait "$server"; status=$?
wait
[ "$status" -eq 0 ] && echo "BASELINE PASS" || echo "BASELINE FAIL (status $status)"
exit "$status"
