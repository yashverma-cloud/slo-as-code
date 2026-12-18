#!/usr/bin/env bash
# Brings the whole stack up: the kind cluster (if it does not exist), the service image built and loaded into the
# node, Prometheus with Alertmanager, the collector and Grafana (Helm), then the service and the load generator.
# Every step converges, so running it again repairs or updates what is there. Prints how long each step took.
source "$(dirname "$0")/lib.sh"
scripts/tools.sh kind kubectl helm

total_start=$SECONDS
step_start=$SECONDS
took() { printf '    took %ss\n' "$((SECONDS - step_start))"; step_start=$SECONDS; }

log "kind cluster '$CLUSTER' ($KIND_NODE_IMAGE)"
if cluster_exists; then
  echo "    exists"
else
  mkdir -p .kube
  kind create cluster --name "$CLUSTER" --image "$KIND_NODE_IMAGE" --config cluster/kind.yaml --kubeconfig "$KUBECONFIG" \
    --wait 120s
  kubectl wait --namespace kube-system --for=condition=Ready pods --all --timeout=120s >/dev/null
  # The node's memory with nothing installed yet, once the control plane has settled.
  sleep 15
  idle=$(docker stats --no-stream --format '{{.MemUsage}}' "$CLUSTER-control-plane")
  mkdir -p "$CACHE_DIR"
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ${idle%% /*}" >"$CACHE_DIR/idle-memory.txt"
  echo "    idle node memory: ${idle%% /*} (docker stats, 15 s after the control plane was ready)"
fi
took

log "service image $APP_IMAGE (base image pinned in versions.env)"
docker build --quiet --build-arg PYTHON_IMAGE="$PYTHON_IMAGE" --tag "$APP_IMAGE" app/ >/dev/null
image_id=$(docker image inspect --format '{{.Id}}' "$APP_IMAGE")
echo "    $image_id"
# kind's own check loads the image again on every run when Docker uses the containerd image store (the IDs differ),
# so the node records which build it has.
node="$CLUSTER-control-plane"
loaded=$(kubectl get node "$node" --output go-template='{{index .metadata.annotations "slo-as-code/loaded-image"}}')
if [[ "$loaded" == "$image_id" ]]; then
  echo "    already in the node"
else
  kind load docker-image "$APP_IMAGE" --name "$CLUSTER" >/dev/null
  kubectl annotate node "$node" --overwrite "slo-as-code/loaded-image=$image_id" >/dev/null
  echo "    loaded into the node"
fi
took

log "namespace $MONITORING_NS, Grafana's admin Secret and the dashboards ConfigMap (dashboards/)"
kubectl create namespace "$MONITORING_NS" --dry-run=client --output yaml | kubectl apply --filename - >/dev/null
if ! kubectl --namespace "$MONITORING_NS" get secret grafana-admin >/dev/null 2>&1; then
  # A random password, made here once; it is never written to Git or to the terminal.
  kubectl --namespace "$MONITORING_NS" create secret generic grafana-admin --from-literal=admin-user=admin \
    --from-file=admin-password=<(python3 -c 'import secrets; print(secrets.token_urlsafe(24), end="")') >/dev/null
  echo "    created the Secret grafana-admin (make grafana-password prints the password)"
fi
render_dashboards | kubectl apply --server-side --field-manager=slo-as-code --filename -
took

for release in $RELEASES; do
  log "helm upgrade --install $release"
  release_args "$release"
  helm upgrade --install "$release" "$CHART" "${ARGS[@]}" --wait --timeout 5m --hide-notes >/dev/null
  helm list --namespace "$MONITORING_NS" --filter "^$release\$" --output json \
    | python3 -c 'import json,sys; r=json.load(sys.stdin)[0]; print("    %s (%s), revision %s, %s" % (r["chart"], r["app_version"], r["revision"], r["status"]))'
  took
done

log "the service and the load generator (deploy/app/), the alert log (deploy/alert-log/)"
render_app "$image_id" | kubectl apply --server-side --field-manager=slo-as-code --filename -
kubectl --namespace "$APP_NS" rollout status deployment/slo-demo --timeout 180s
kubectl --namespace "$APP_NS" rollout status deployment/loadgen --timeout 180s
kubectl --namespace "$MONITORING_NS" rollout status deployment/alert-log --timeout 180s
took

log "the service's metrics in Prometheus (service -> collector -> Prometheus)"
query=$(python3 -c 'import urllib.parse; print(urllib.parse.quote("count(slo_demo_requests_total)"))')
until prom_get "/api/v1/query?query=$query" 2>/dev/null | grep -q '"value"'; do
  (( SECONDS - step_start < 180 )) || die "no slo_demo_requests_total in Prometheus after 180 s: see docs/runbook.md"
  sleep 5
done
echo "    slo_demo_requests_total is in Prometheus"
took

log "up in $((SECONDS - total_start))s. Next: make status, make grafana (http://localhost:3000), make load RATE=..., make faults ..."
