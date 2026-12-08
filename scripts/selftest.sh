#!/usr/bin/env bash
# Proves that the checks in scripts/lint.sh can fail. First the unmodified copy of the repository must pass every
# check; then, for each planted error below, a fresh copy gets that one error and the check that should catch it must
# fail with the expected message. Fails if a check passes, or fails for another reason.
source "$(dirname "$0")/lib.sh"

base=$(mktemp -d)
trap 'rm -rf "$base"' EXIT
n=0
missed=()

# copy <dir>: the working tree without the local folders, sharing the tools, the virtualenv and the download caches.
copy() {
  local dir=$1
  mkdir -p "$dir/.cache" "$CACHE_DIR/charts" "$CACHE_DIR/kubeconform"
  tar -C "$ROOT" --exclude=./bin --exclude=./.cache --exclude=./.kube --exclude=./.venv --exclude=./.git \
    --exclude=__pycache__ -cf - . | tar -C "$dir" -xf -
  ln -s "$TOOLS_DIR" "$dir/bin"
  ln -s "$ROOT/.venv" "$dir/.venv"
  ln -s "$CACHE_DIR/charts" "$dir/.cache/charts"
  ln -s "$CACHE_DIR/kubeconform" "$dir/.cache/kubeconform"
}

# plant <check> <file> <text> <replacement> <expected message, extended regex> <the error, in words>
# Replaces the first occurrence of the text (it must be there) in a fresh copy, then runs the check on that copy.
plant() {
  local check=$1 file=$2 text=$3 replacement=$4 expected=$5 what=$6 dir out
  n=$((n + 1))
  dir="$base/$n-$check"
  copy "$dir"
  python3 -I - "$dir/$file" "$text" "$replacement" <<'EOF' || die "the error was not planted: $what"
import pathlib, sys
path, text, replacement = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
content = path.read_text(encoding="utf-8")
if text not in content:
    sys.exit(f"{path.name} does not contain {text!r}")
path.write_text(content.replace(text, replacement, 1), encoding="utf-8")
EOF
  if out=$("$dir/scripts/lint.sh" "$check" 2>&1); then
    printf '    MISSED  %-12s %s\n' "$check" "$what"
    missed+=("$check: $what (the check passed)")
  elif grep -qE -- "$expected" <<<"$out"; then
    printf '    caught  %-12s %s\n' "$check" "$what"
    grep -E -m1 -- "$expected" <<<"$out" | cut -c1-160 | sed 's/^ */            /'
  else
    printf '    WRONG   %-12s %s: it failed, but without /%s/\n' "$check" "$what" "$expected"
    tail -5 <<<"$out" | sed 's/^/            /'
    missed+=("$check: $what (failed for another reason)")
  fi
  rm -rf "$dir"
}

log "the unmodified copy passes every check"
copy "$base/clean"
"$base/clean/scripts/lint.sh" >"$base/clean.log" 2>&1 || { cat "$base/clean.log"; die "the unmodified copy fails"; }
grep -E '^==> [0-9]+ checks passed' "$base/clean.log" | sed 's/^==> /    /'
rm -rf "$base/clean"

log "one planted error per copy; each must make its check fail"
plant yamllint deploy/app/namespace.yaml 'kind: Namespace' $'kind: Namespace\nkind: Namespace' \
  'duplication of key "kind"' 'a key given twice in a manifest'
plant pins deploy/app/loadgen.yaml 'image: slo-demo:0.1.0' 'image: slo-demo:latest' \
  'is not pinned by digest' 'an image by tag, not by digest'
plant pins .github/workflows/ci.yaml 'actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1' 'actions/checkout@v7' \
  'is not pinned to a commit' 'an action by tag, not by commit'
plant kubeconform deploy/app/slo-demo.yaml 'readinessProbe:' 'readynessProbe:' \
  "additional properties 'readynessProbe' not allowed" 'a misspelled field in a Deployment'
plant prometheus deploy/helm/prometheus.yaml 'scrape_timeout: 10s' 'scrape_timeout: 20s' \
  'scrape timeout greater than scrape interval' 'a scrape timeout longer than the scrape interval'
plant rules rules/slo-demo.rules.yml 'sum by (status_class) (rate(' 'sum by (status_class (rate(' \
  'could not parse expression' 'broken PromQL in a recording rule'
plant rules rules/tests/slo-demo.test.yml 'value: 19' 'value: 18' \
  'FAILED' 'a wrong expected value in a rule unit test'
plant alertmanager deploy/helm/prometheus.yaml 'receiver: "null"' 'receiver: nobody' \
  'undefined receiver "nobody"' 'a route to a receiver that does not exist'
plant collector deploy/helm/otel-collector.yaml 'exporters: [prometheus]' 'exporters: [prometheus, debug]' \
  'references exporter "debug" which is not configured' 'a pipeline exporter that is not configured'
plant collector deploy/app/slo-demo.yaml 'otel-collector.monitoring.svc:4318' 'otel-collector.monitoring.svc:4317' \
  'does not match the collector' 'the service sending its metrics to the wrong port'
plant dashboards dashboards/slo-demo.json '"schemaVersion": 42,' '"schemaVersion": 42' \
  'not valid JSON' 'a missing comma in a dashboard'
plant dashboards dashboards/slo-demo.json 'histogram_quantile(0.99, sum by (le) (le:' 'histogram_quantile(0.99 sum by (le) (le:' \
  'could not parse expression' 'broken PromQL in a panel'
plant dashboards dashboards/slo-demo.json '"uid": "prometheus"' '"uid": "prom"' \
  'unknown data source' 'a panel reading a data source that does not exist'
plant dashboards dashboards/slo-demo.json '"gridPos": {"h": 4, "w": 6, "x": 6, "y": 1}' '"gridPos": {"h": 4, "w": 6, "x": 3, "y": 1}' \
  'overlaps' 'two panels on top of each other'
plant unit app/slo_demo/faults.py '0.0 <= value <= 1.0' '0.0 <= value <= 2.0' \
  'FAILED' 'the service accepting an error rate above 1'

if (( ${#missed[@]} )); then
  log "${#missed[@]} of $n planted errors were not caught"
  printf '    %s\n' "${missed[@]}"
  exit 1
fi
log "all $n planted errors caught"
