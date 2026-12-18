#!/usr/bin/env bash
# The checks CI runs on every pull request (`make lint` runs the same script). They read the manifests the cluster
# gets: the pinned charts rendered with the values in Git, the dashboards ConfigMap and the service's Kustomize files.
# Every check says what it evaluated, so that a pass cannot mean that nothing was checked; scripts/selftest.sh proves
# that each one fails on a planted error.
# Usage: scripts/lint.sh [check...]   (no arguments: all of them, in this order)
source "$(dirname "$0")/lib.sh"

all_checks=(yamllint pins kubeconform prometheus slo rules alertmanager collector dashboards unit)
declare -A about=(
  [yamllint]="yamllint --strict on every YAML file"
  [pins]="every image pinned by digest, every action by commit"
  [kubeconform]="the rendered manifests against the Kubernetes $KUBERNETES_VERSION schemas (strict)"
  [prometheus]="promtool check config on the server's rendered prometheus.yml and the rule files it loads"
  [slo]="the SLO rules in rules/ are what Sloth generates from the specs in slo/, and the live spec mirrors production"
  [rules]="promtool check rules, and the rule unit tests in rules/tests/ (their groups in dependency order)"
  [alertmanager]="amtool check-config on the rendered alertmanager.yml, every alert's route, the webhooks' wiring"
  [collector]="otelcol validate on the rendered collector config, and the metrics path from service to Prometheus"
  [dashboards]="the dashboards in dashboards/: JSON, ids, layout, data sources, every query's PromQL"
  [unit]="the unit tests of the service and the alert log"
)

py=.venv/bin/python
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
rendered=$work/rendered

# render: the manifests, rendered once per run.
render() { [[ -d "$rendered" ]] || render_all "$rendered"; }

# run_quiet <what> <command...>: runs the command and prints its output on stdout (for the caller to read) if it
# passes, or on stderr if it fails, and then stops.
run_quiet() {
  local what=$1 out
  shift
  out=$("$@" 2>&1) || { echo "$out" >&2; die "$what failed"; }
  printf '%s' "$out"
}

check_yamllint() {
  local files
  files=$(yamllint --list-files . | wc -l)
  (( files > 0 )) || die "yamllint found no YAML files"
  # One line per problem; in GitHub Actions yamllint would otherwise write workflow annotations, and the selftest's
  # planted errors would show as errors on the pull request.
  yamllint --strict --format parsable .
  echo "    ok: $files files"
}

check_pins() {
  render
  "$py" scripts/checks.py pins versions.env app/Dockerfile .github/workflows "$rendered"/*.yaml
}

check_kubeconform() {
  local summary
  render
  mkdir -p "$CACHE_DIR/kubeconform"
  summary=$(run_quiet kubeconform kubeconform -strict -summary -cache "$CACHE_DIR/kubeconform" \
    -kubernetes-version "$KUBERNETES_VERSION" "$rendered"/*.yaml)
  [[ $summary =~ Summary:\ ([0-9]+)\ resources\ found\ in\ ([0-9]+)\ files\ -\ Valid:\ ([0-9]+) ]] \
    || die "no kubeconform summary: $summary"
  (( BASH_REMATCH[1] > 0 && BASH_REMATCH[3] == BASH_REMATCH[1] )) \
    || die "kubeconform validated ${BASH_REMATCH[3]} of ${BASH_REMATCH[1]} resources: $summary"
  echo "    ok: ${BASH_REMATCH[1]} resources in ${BASH_REMATCH[2]} files, all valid"
}

check_prometheus() {
  local dir=$work/prometheus out found expected jobs
  render
  mkdir -p "$dir/config" "$dir/serviceaccount"
  "$py" scripts/checks.py configmap "$rendered/prometheus.yaml" prometheus-server "$dir/config"
  # The server reads its config and rules from /etc/config, and its Kubernetes credentials from the service account
  # mount. Point those paths at the extracted files (and empty stand-ins for the credentials), so that promtool checks
  # the rule files the server would load, not just the syntax.
  sed -i "s#/etc/config/#$dir/config/#g; s#/var/run/secrets/kubernetes.io/serviceaccount/#$dir/serviceaccount/#g" \
    "$dir/config/prometheus.yml"
  touch "$dir/serviceaccount/token" "$dir/serviceaccount/ca.crt"
  out=$(run_quiet "promtool check config" promtool check config --lint=all --lint-fatal "$dir/config/prometheus.yml")
  [[ $out =~ SUCCESS:\ ([0-9]+)\ rule\ files\ found ]] || { echo "$out"; die "promtool reported no rule files"; }
  found=${BASH_REMATCH[1]}
  expected=$(find rules -maxdepth 1 -name '*.yml' | wc -l)
  (( found > 0 && found == expected )) \
    || die "the server loads $found rule files but rules/ has $expected (rule files must be named *.rules.yml)"
  jobs=$(grep -c 'job_name:' "$dir/config/prometheus.yml")
  echo "    ok: prometheus.yml ($jobs scrape jobs) and the $found rule files it loads"
}

# check_slo: Sloth regenerates every rule file into a scratch folder, and each must equal the committed one: a hand
# edit of a generated file, or a spec changed without regenerating, fails here.
check_slo() {
  local dir=$work/slo specs=$work/slo-specs spec file count=0
  scripts/slo.sh specs >"$specs"
  "$py" scripts/checks.py slo "$specs" slo rules
  run_quiet "sloth generate" scripts/slo.sh generate "$dir" >/dev/null
  while read -r spec file _; do
    if ! diff -u "rules/$file" "$dir/$file" >"$work/slo.diff"; then
      sed -n '3,40p' "$work/slo.diff"
      die "rules/$file is not what Sloth generates from $spec: run make slo-generate and commit the result"
    fi
    count=$((count + 1))
  done <"$specs"
  echo "    ok: the $count generated rule files are identical to what Sloth $SLOTH_VERSION generates now"
}

check_rules() {
  local rule_files=(rules/*.rules.yml) test_files=(rules/tests/*.yml) out rules
  [[ -e "${rule_files[0]}" ]] || die "no rule files (rules/*.rules.yml)"
  [[ -e "${test_files[0]}" ]] || die "no rule unit tests (rules/tests/*.yml)"
  out=$(run_quiet "promtool check rules" promtool check rules --lint=all --lint-fatal "${rule_files[@]}")
  rules=$(grep -oE 'SUCCESS: [0-9]+ rules found' <<<"$out" | awk '{n += $2} END {print n + 0}')
  (( rules > 0 )) || { echo "$out"; die "promtool found no rules"; }
  "$py" scripts/checks.py ruleorder "${test_files[@]}"
  out=$(run_quiet "promtool test rules" promtool test rules "${test_files[@]}")
  (( $(grep -c 'SUCCESS' <<<"$out") == ${#test_files[@]} )) || { echo "$out"; die "not every test file reported SUCCESS"; }
  echo "    ok: $rules rules in ${#rule_files[@]} files; ${#test_files[@]} unit test files pass"
}

check_alertmanager() {
  local dir=$work/alertmanager out
  render
  mkdir -p "$dir"
  "$py" scripts/checks.py configmap "$rendered/prometheus.yaml" prometheus-alertmanager "$dir"
  out=$(run_quiet "amtool check-config" amtool check-config "$dir/alertmanager.yml")
  [[ $out =~ -\ route && $out =~ ([0-9]+)\ receivers ]] && (( BASH_REMATCH[1] > 0 )) \
    || { echo "$out"; die "amtool found no route or no receivers"; }
  echo "    ok: alertmanager.yml, a route and ${BASH_REMATCH[1]} receivers"
  "$py" scripts/checks.py alertroutes "$dir/alertmanager.yml" rules/*.rules.yml
  "$py" scripts/checks.py webhooks "$dir/alertmanager.yml" "$rendered/app.yaml"
}

check_collector() {
  local dir=$work/collector
  render
  mkdir -p "$dir"
  "$py" scripts/checks.py configmap "$rendered/otel-collector.yaml" otel-collector "$dir"
  # The chart's config takes the pod's IP from the environment.
  run_quiet "otelcol validate" env MY_POD_IP=127.0.0.1 otelcol validate --config="file:$dir/relay" >/dev/null
  "$py" scripts/checks.py wiring "$dir/relay" "$rendered/app.yaml" "$rendered/prometheus.yaml"
}

check_dashboards() {
  "$py" scripts/checks.py dashboards dashboards deploy/helm/grafana.yaml
}

check_unit() {
  local out
  out=$(cd app && run_quiet "the unit tests" env PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests)
  [[ $out =~ Ran\ ([0-9]+)\ test ]] && (( BASH_REMATCH[1] > 0 )) || { echo "$out"; die "no unit tests ran"; }
  echo "    ok: ${BASH_REMATCH[1]} tests"
}

checks=("$@")
(( ${#checks[@]} )) || checks=("${all_checks[@]}")
for check in "${checks[@]}"; do
  [[ -n "${about[$check]:-}" ]] || die "unknown check: $check (the checks: ${all_checks[*]})"
done
for check in "${checks[@]}"; do
  log "$check: ${about[$check]}"
  "check_$check"
done
log "${#checks[@]} checks passed: ${checks[*]}"
