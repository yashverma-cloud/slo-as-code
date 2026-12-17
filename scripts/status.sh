#!/usr/bin/env bash
# What is running and how it is doing: the node, the pods, the Helm releases, the settings in force, the scrape
# targets, the service's numbers over the last five minutes, the SLOs and alerts, the dashboard's panels and the
# memory each pod uses.
source "$(dirname "$0")/lib.sh"
cluster_exists || die "no cluster named $CLUSTER: run make up"

log "node"
kubectl get nodes
docker stats --no-stream --format '    node container {{.Name}}: memory {{.MemUsage}}, CPU {{.CPUPerc}}' "$CLUSTER-control-plane"
[[ -f "$CACHE_DIR/idle-memory.txt" ]] && echo "    idle when created: $(cut -d' ' -f2 "$CACHE_DIR/idle-memory.txt") ($(cut -d' ' -f1 "$CACHE_DIR/idle-memory.txt"))"

log "pods"
kubectl get pods --namespace "$MONITORING_NS"
kubectl get pods --namespace "$APP_NS"

log "Helm releases"
helm list --namespace "$MONITORING_NS"

log "settings (ConfigMaps in $APP_NS)"
echo "    load rate: $(kubectl -n "$APP_NS" get configmap loadgen -o jsonpath='{.data.rate}') requests/s"
echo "    faults:    $(kubectl -n "$APP_NS" get configmap slo-demo-faults -o jsonpath='error_rate={.data.error_rate} added_latency_ms={.data.added_latency_ms}')"

log "Prometheus scrape targets"
scripts/prom.py targets

work='job="slo-demo", http_route="/work"'
log "the service, last 5 minutes (Prometheus)"
scripts/prom.py query \
  "requests|reqps|sum(rate(slo_demo_requests_total{$work}[5m]))" \
  "requests by pod|reqps|sum by (instance) (rate(slo_demo_requests_total{$work}[5m])) > 0" \
  "error ratio (5xx)|ratio|(sum(rate(slo_demo_requests_total{$work, status_class=\"5xx\"}[5m])) or vector(0)) / sum(rate(slo_demo_requests_total{$work}[5m]))" \
  "latency p50|s|histogram_quantile(0.50, sum by (le) (rate(http_server_request_duration_seconds_bucket{$work}[5m])))" \
  "latency p95|s|histogram_quantile(0.95, sum by (le) (rate(http_server_request_duration_seconds_bucket{$work}[5m])))" \
  "latency p99|s|histogram_quantile(0.99, sum by (le) (rate(http_server_request_duration_seconds_bucket{$work}[5m])))" \
  "injected error rate (highest pod)|ratio|max(slo_demo_fault_error_ratio)" \
  "injected added latency (highest pod)|s|max(slo_demo_fault_added_latency_seconds)"

log "SLOs (rules from slo/): error budget left over the history Prometheus holds, burn rate over the shortest window"
scripts/prom.py query \
  "budget left|ratio|sum by (sloth_service, sloth_slo) (slo:period_error_budget_remaining:ratio)" \
  "burn rate now|count|sum by (sloth_service, sloth_slo) (slo:current_burn_rate:ratio)"
scripts/prom.py alerts

log "dashboard panels with data, last 5 minutes (queried through Grafana)"
scripts/prom.py panels slo-demo

# cAdvisor's samples carry their own timestamps, so a deleted pod gets no staleness marker and an instant selector
# would show it for five more minutes; last_over_time over one minute shows only the pods that are still reporting.
pods="container!=\"\", namespace=~\"$APP_NS|$MONITORING_NS\""
log "memory by pod (working set, cAdvisor)"
scripts/prom.py query \
  "memory|bytes|sort_desc(sum by (namespace, pod) (last_over_time(container_memory_working_set_bytes{$pods}[1m])))" \
  "total, these pods|bytes|sum(last_over_time(container_memory_working_set_bytes{$pods}[1m]))"
