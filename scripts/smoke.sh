#!/usr/bin/env bash
# Builds the service image and runs it the way the cluster does: as its own non-root user, on a read-only root
# filesystem, with no capabilities, its fault settings in a mounted folder. Then changes those settings and checks
# that the running service follows them with no restart: every request fails at error_rate 1, and requests slow down
# by the added latency. Last, the alert log from the same image receives a notification as Alertmanager sends it,
# logs one line per alert and refuses what is not a notification. Needs Docker; no cluster.
source "$(dirname "$0")/lib.sh"

name=slo-demo-smoke
alertlog=slo-demo-smoke-alertlog
faults=$(mktemp -d)
trap 'docker rm --force "$name" "$alertlog" >/dev/null 2>&1 || true; rm -rf "$faults"' EXIT
chmod 755 "$faults"

# set_fault <name> <value>: written to a new file and renamed into place, as the kubelet swaps a ConfigMap's files.
set_fault() { printf '%s\n' "$2" >"$faults/.$1"; chmod 644 "$faults/.$1"; mv "$faults/.$1" "$faults/$1"; }
# statuses <n>: sends n requests to /work and prints how many got each status code, e.g. "20x200".
statuses() {
  local _
  for _ in $(seq "$1"); do curl -s -o /dev/null -w '%{http_code}\n' "$url/work"; done | sort | uniq -c \
    | awk '{printf "%s%sx%s", sep, $1, $2; sep=" "} END {print ""}'
}
# seconds: the time one request to /work takes.
seconds() { curl -s -o /dev/null -w '%{time_total}' "$url/work"; }
# wait_until <description> <command...>: retries the command every 0.2 s for up to 15 s; prints how long it took.
wait_until() {
  local what=$1 start=$EPOCHREALTIME
  shift
  until "$@"; do
    awk -v s="$start" -v n="$EPOCHREALTIME" 'BEGIN {exit !(n - s > 15)}' && { docker logs "$name" | tail -20; die "$what: not within 15 s"; }
    sleep 0.2
  done
  awk -v s="$start" -v n="$EPOCHREALTIME" -v w="$what" 'BEGIN {printf "    %s after %.1f s\n", w, n - s}'
}

set_fault error_rate 0
set_fault added_latency_ms 0

log "docker build $APP_IMAGE"
start=$SECONDS
docker build --quiet --build-arg PYTHON_IMAGE="$PYTHON_IMAGE" --tag "$APP_IMAGE" app/ >/dev/null
docker image inspect --format '    {{.Id}}: {{.Size}} bytes, user {{.Config.User}}' "$APP_IMAGE"
echo "    took $((SECONDS - start))s"

log "run it as the cluster does: its own user, read-only root filesystem, no capabilities"
docker run --detach --name "$name" --read-only --tmpfs /tmp:size=16m --cap-drop ALL \
  --security-opt no-new-privileges --env FAULTS_DIR=/etc/faults --volume "$faults:/etc/faults:ro" \
  --publish 127.0.0.1::8080 "$APP_IMAGE" >/dev/null
url="http://$(docker port "$name" 8080/tcp | head -1)"
ready() { [[ $(curl -s -o /dev/null -w '%{http_code}' "$url/readyz") == 200 ]]; }
wait_until "ready" ready
docker exec "$name" id | sed 's/^/    /'

log "no faults: 20 requests"
got=$(statuses 20)
echo "    $got"
[[ $got == "20x200" ]] || die "expected 20 responses with status 200"

log "error_rate 1, set at runtime"
set_fault error_rate 1
failing() { [[ $(curl -s -o /dev/null -w '%{http_code}' "$url/work") == 500 ]]; }
wait_until "applied" failing
got=$(statuses 20)
echo "    $got"
[[ $got == "20x500" ]] || die "expected 20 responses with status 500"

log "error_rate 0 and added_latency_ms 300, set at runtime"
set_fault error_rate 0
set_fault added_latency_ms 300
slow() { awk -v t="$(seconds)" 'BEGIN {exit !(t >= 0.3)}'; }
wait_until "applied" slow
times=$(for _ in 1 2 3 4 5; do seconds; echo; done | sort -n | xargs)
echo "    5 requests took (s): $times"
awk -v t="${times%% *}" 'BEGIN {exit !(t >= 0.3)}' || die "a request took less than the added 300 ms"
got=$(statuses 5)
[[ $got == "5x200" ]] || die "expected 5 responses with status 200, got $got"

log "the service's log of the settings it applied"
docker logs "$name" 2>&1 | grep -E 'starting with faults|applied faults' | sed 's/^/    /'

log "the alert log (python -m slo_demo.alertlog), run the same way"
docker run --detach --name "$alertlog" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --publish 127.0.0.1::8080 "$APP_IMAGE" python -m slo_demo.alertlog >/dev/null
alert_url="http://$(docker port "$alertlog" 8080/tcp | head -1)"
alertlog_ready() { [[ $(curl -s -o /dev/null -w '%{http_code}' "$alert_url/healthz") == 200 ]]; }
wait_until "ready" alertlog_ready
notification='{"version":"4","status":"firing","receiver":"page","alerts":[
  {"status":"firing","labels":{"alertname":"SmokeTest","severity":"page"},"startsAt":"2026-01-01T00:00:00Z"},
  {"status":"resolved","labels":{"alertname":"SmokeTest","severity":"page","pod":"b"},"startsAt":"2026-01-01T00:00:00Z",
   "endsAt":"2026-01-01T00:01:00Z"}]}'
got=$(curl -s -w ' %{http_code}' --data "$notification" -H 'Content-Type: application/json' "$alert_url/page" | tr -d '\n')
echo "    a notification of 2 alerts: $got"
[[ $got == "logged 2 alerts 200" ]] || die "the alert log did not take the notification"
got=$(curl -s -o /dev/null -w '%{http_code}' --data 'not json' "$alert_url/page")
echo "    a body that is not a notification: $got"
[[ $got == 400 ]] || die "expected status 400 for a body that is not a notification"
lines=$(docker logs "$alertlog" 2>/dev/null | grep -c '"event":"alert"' || true)
docker logs "$alertlog" 2>/dev/null | grep '"event":"alert"' | cut -c1-150 | sed 's/^/    /'
(( lines == 2 )) || die "expected 2 alert lines in the log, got $lines"
log "smoke test passed"
