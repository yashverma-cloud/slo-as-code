# Shared setup for the scripts in this folder. Sourced, not run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
# shellcheck source=../versions.env
source versions.env

TOOLS_DIR="$ROOT/bin"
CACHE_DIR="$ROOT/.cache"
export PATH="$TOOLS_DIR:$PATH"
export KUBECONFIG="${KUBECONFIG:-$ROOT/.kube/config}"
CLUSTER="${CLUSTER:-slo}"
MONITORING_NS=monitoring
APP_NS=demo
# The Helm releases, in install order: the collector before the service sends to it, Grafana last.
RELEASES="prometheus otel-collector grafana"

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

cluster_exists() { kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; }

# chart_file <chart>: prints the path of the pinned chart archive, downloaded on first use and checked against its
# sha256 on every use.
chart_file() {
  local chart=$1 version sum url file
  case $chart in
    prometheus)
      version=$PROMETHEUS_CHART_VERSION sum=$PROMETHEUS_CHART_SHA256
      url="https://github.com/prometheus-community/helm-charts/releases/download/prometheus-$version/prometheus-$version.tgz" ;;
    grafana)
      version=$GRAFANA_CHART_VERSION sum=$GRAFANA_CHART_SHA256
      url="https://github.com/grafana-community/helm-charts/releases/download/grafana-$version/grafana-$version.tgz" ;;
    opentelemetry-collector)
      version=$OTEL_COLLECTOR_CHART_VERSION sum=$OTEL_COLLECTOR_CHART_SHA256
      url="https://github.com/open-telemetry/opentelemetry-helm-charts/releases/download/opentelemetry-collector-$version/opentelemetry-collector-$version.tgz" ;;
    *) die "unknown chart: $chart" ;;
  esac
  file="$CACHE_DIR/charts/$chart-$version.tgz"
  if [[ ! -f "$file" ]]; then
    mkdir -p "$CACHE_DIR/charts"
    curl -fsSL --retry 3 -o "$file.part" "$url"
    mv "$file.part" "$file"
  fi
  echo "$sum  $file" | sha256sum --check --quiet - >&2 || { rm -f "$file"; die "sha256 mismatch for $url"; }
  echo "$file"
}

# release_args <release>: sets CHART (the pinned archive) and ARGS (the namespace, the values file in deploy/helm/,
# the image digests from versions.env and, for Prometheus, every rule file in rules/) for `helm upgrade --install`
# and `helm template`, so the cluster and CI get exactly the same release.
release_args() {
  local release=$1 file key
  ARGS=(--namespace "$MONITORING_NS" --values "deploy/helm/$release.yaml")
  case $release in
    prometheus)
      CHART=$(chart_file prometheus)
      ARGS+=(--set "server.image.digest=$PROMETHEUS_IMAGE_DIGEST"
        --set "configmapReload.prometheus.image.tag=$CONFIG_RELOADER_VERSION"
        --set "configmapReload.prometheus.image.digest=$CONFIG_RELOADER_IMAGE_DIGEST"
        # The Alertmanager chart has no digest field; an image reference may carry the tag and the digest.
        --set "alertmanager.image.tag=$ALERTMANAGER_VERSION@$ALERTMANAGER_IMAGE_DIGEST"
        --set "alertmanager.configmapReload.image.tag=$CONFIG_RELOADER_VERSION@$CONFIG_RELOADER_IMAGE_DIGEST")
      # Each rule file becomes a key of the server's ConfigMap, mounted in /etc/config (prometheus.yml loads
      # /etc/config/*.rules.yml). A file name's dots are escaped: --set reads a dot as a level.
      for file in rules/*.rules.yml; do
        [[ -e "$file" ]] || continue
        key=$(basename "$file")
        ARGS+=(--set-file "ruleFiles.${key//./\\.}=$file")
      done
      ;;
    otel-collector)
      CHART=$(chart_file opentelemetry-collector)
      ARGS+=(--set "image.tag=$OTELCOL_VERSION" --set "image.digest=$OTELCOL_IMAGE_DIGEST") ;;
    grafana)
      CHART=$(chart_file grafana)
      # The Grafana chart takes the digest without its "sha256:" prefix.
      ARGS+=(--set "image.tag=$GRAFANA_VERSION-distroless" --set "image.sha=${GRAFANA_IMAGE_DIGEST#sha256:}") ;;
    *) die "unknown release: $release" ;;
  esac
}

# render_dashboards: prints the ConfigMap that holds every dashboard in dashboards/ (the Grafana chart mounts it as a
# dashboard provider). Built here rather than by the chart's own dashboards value, which adds an init container.
render_dashboards() {
  kubectl create configmap grafana-dashboards --namespace "$MONITORING_NS" --from-file=dashboards/ \
    --dry-run=client --output yaml
}

# render_app [image id]: prints the service and the load generator (deploy/app/, Kustomize) and the alert log
# (deploy/alert-log/), all from the service's image, with the image ID in their pod templates (the tag stays the same
# between builds).
render_app() {
  { kubectl kustomize deploy/app; echo "---"; kubectl kustomize deploy/alert-log; } \
    | sed "s|slo-as-code/image-id: unset|slo-as-code/image-id: ${1:-unset}|"
}

# render_all <dir>: writes every manifest the cluster gets into <dir>, one file per source (the checks read these).
render_all() {
  local dir=$1 release
  mkdir -p "$dir"
  for release in $RELEASES; do
    release_args "$release"
    helm template "$release" "$CHART" "${ARGS[@]}" --kube-version "$KUBERNETES_VERSION" >"$dir/$release.yaml"
  done
  render_dashboards >"$dir/dashboards.yaml"
  render_app >"$dir/app.yaml"
}

# prom_get <path>: GET from the Prometheus HTTP API through the Kubernetes API server's service proxy (no port-forward).
prom_get() {
  kubectl get --raw "/api/v1/namespaces/$MONITORING_NS/services/http:prometheus-server:80/proxy$1"
}
