#!/usr/bin/env bash
# Requires a fresh v1 deployment. Exercise the real ingress, not pod port-forward.
set -euo pipefail
K=(kubectl --context "kind-${CLUSTER:-rollout-lab}" -n rollout-lab)
URL=http://rollout-lab.localtest.me:8080
CURL=(curl --noproxy '*' --resolve rollout-lab.localtest.me:8080:127.0.0.1 --connect-timeout 2 --max-time 4 --silent --show-error)
log=$(mktemp)
monitor_pid=''
cleanup() {
  if [[ -n "$monitor_pid" ]]; then kill "$monitor_pid" 2>/dev/null || true; wait "$monitor_pid" 2>/dev/null || true; fi
  rm -f "$log"
}
trap cleanup EXIT

version() {
  "${CURL[@]}" --fail "$URL/" | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])'
}
wait_version() {
  for ((i=0; i<60; i++)); do
    if [[ "$(version 2>/dev/null)" == "$1" ]]; then return 0; fi
    sleep 1
  done
  echo "Expected version $1 via ingress" >&2; return 1
}
start_monitor() {
  : > "$log"
  (
    while true; do
      code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "$URL/" 2>/dev/null) || code=transport-error
      printf '%s\n' "$code" >> "$log"
      sleep 0.25
    done
  ) &
  monitor_pid=$!
  for ((i=0;i<30;i++)); do [[ -s "$log" ]] && return 0; sleep 0.2; done
  echo 'Traffic monitor failed to start' >&2; return 1
}
stop_monitor() {
  kill "$monitor_pid" 2>/dev/null || true
  wait "$monitor_pid" 2>/dev/null || true
  monitor_pid=''
  echo "Traffic samples: $(wc -l < "$log")"
  sort "$log" | uniq -c
  [[ -s "$log" ]] && ! grep -qvx '200' "$log"
}
assert_capacity() {
  "${K[@]}" get deploy rollout-lab -o json | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["status"].get("availableReplicas",0) >= d["spec"]["replicas"] >= 2, d["status"]'
}
wait_version v1
assert_capacity
"${CURL[@]}" --fail "$URL/metrics" | grep 'app_info{version="v1"}'
start_monitor
make release VERSION=v2
wait_version v2
assert_capacity
stop_monitor

start_monitor
make bad-release
assert_capacity
# Bad pods must not replace healthy v2 endpoints.
for ((i=0;i<10;i++)); do [[ "$(version)" == v2 ]]; done
make rollback
wait_version v2
assert_capacity
stop_monitor

echo 'PASS: good rollout, failed readiness, rollback and sampled ingress traffic.'
