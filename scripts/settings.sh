#!/usr/bin/env bash
# Changes the load generator's rate or the service's injected faults while everything runs, then waits until every
# pod has applied the change (each logs it) and prints how long that took.
# Usage: scripts/settings.sh load <requests per second>
#        scripts/settings.sh faults <error rate, 0 to 1> <added latency in ms>
source "$(dirname "$0")/lib.sh"

number='^[0-9]+([.][0-9]+)?$'
# in_range <value> <low> <high>: the same limits the programs apply (faults.py, loadgen.py), checked here so that a
# value they would refuse is not left waiting for a change that never comes.
in_range() { python3 -c 'import sys; sys.exit(not float(sys.argv[2]) <= float(sys.argv[1]) <= float(sys.argv[3]))' "$@"; }
case ${1:-} in
  load)
    rate=${2:-}
    [[ "$rate" =~ $number ]] && in_range "$rate" 0 1000 || die "usage: make load RATE=<requests per second, 0 to 1000>"
    configmap=loadgen selector=app.kubernetes.io/name=loadgen
    data="{\"rate\":\"$rate\"}"
    # loadgen.py prints {"event": "rate", "rate": <float>, ...} when it applies a new rate.
    expect=$(python3 -c 'import json,sys; print("\"event\": \"rate\", \"rate\": " + json.dumps(float(sys.argv[1])))' "$rate")
    ;;
  faults)
    error_rate=${2:-} latency=${3:-}
    [[ "$error_rate" =~ $number && "$latency" =~ ^[0-9]+$ ]] && in_range "$error_rate" 0 1 && in_range "$latency" 0 10000 \
      || die "usage: make faults ERROR_RATE=<0 to 1> LATENCY_MS=<whole milliseconds, 0 to 10000>"
    configmap=slo-demo-faults selector=app.kubernetes.io/name=slo-demo
    data="{\"error_rate\":\"$error_rate\",\"added_latency_ms\":\"$latency\"}"
    # app.py logs "applied faults: error_rate=<%g> added_latency_ms=<int>" when the settings change.
    expect=$(python3 -c 'import sys; print(f"applied faults: error_rate={float(sys.argv[1]):g} added_latency_ms={int(sys.argv[2])}")' \
      "$error_rate" "$latency")
    ;;
  *) die "usage: scripts/settings.sh load <rate> | faults <error_rate> <added_latency_ms>" ;;
esac

current=$(kubectl --namespace "$APP_NS" get configmap "$configmap" --output jsonpath='{.data}')
if [[ "$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]) == {**json.loads(sys.argv[1]), **json.loads(sys.argv[2])})' "$current" "$data")" == True ]]; then
  echo "already set: $current"
  exit 0
fi

since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
start=$SECONDS
kubectl --namespace "$APP_NS" patch configmap "$configmap" --type merge --patch "{\"data\":$data}" >/dev/null
echo "set $configmap: $data at $since; waiting for every pod to apply it"
pods=$(kubectl --namespace "$APP_NS" get pods --selector "$selector" --field-selector status.phase=Running --output name)
for pod in $pods; do
  until kubectl --namespace "$APP_NS" logs "$pod" --since-time "$since" | grep -qF "$expect"; do
    (( SECONDS - start < 120 )) || die "$pod has not applied the change after 120 s"
    sleep 1
  done
  printf '    %-40s applied after %ss\n' "${pod#pod/}" "$((SECONDS - start))"
done
