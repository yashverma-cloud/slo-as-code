#!/usr/bin/env bash
# Proves that the checks in scripts/lint.sh and the secret scan (scripts/secret-scan.sh) can fail. First the
# unmodified copy of the repository must pass every check; then, for each planted error below, a fresh copy gets that
# one error and the check that should catch it must fail with the expected message. Fails if a check passes, or fails
# for another reason.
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

# verdict <check> <the error, in words> <expected message, extended regex> <command...>: runs the check on a copy
# that holds one planted error, and records whether it failed with the expected message.
verdict() {
  local check=$1 what=$2 expected=$3 out
  shift 3
  if out=$("$@" 2>&1); then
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
}

# plant <check> <file> <text> <replacement> <expected message, extended regex> <the error, in words>
# Replaces the first occurrence of the text (it must be there) in a fresh copy, then runs the check on that copy.
plant() {
  local check=$1 file=$2 text=$3 replacement=$4 expected=$5 what=$6 dir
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
  verdict "$check" "$what" "$expected" "$dir/scripts/lint.sh" "$check"
  rm -rf "$dir"
}

# git_copy <dir>: a copy that is also a Git repository, for the secret scan, which reads the history: the working
# tree committed on main. Plumbing commands only, so no hooks run and no user configuration is needed.
export GIT_AUTHOR_NAME=selftest GIT_AUTHOR_EMAIL=selftest@example.invalid
export GIT_COMMITTER_NAME=selftest GIT_COMMITTER_EMAIL=selftest@example.invalid
git_copy() {
  local dir=$1 tree
  copy "$dir"
  git -C "$dir" init -q -b main
  git -C "$dir" add -A -- . ':!bin' ':!.venv'
  tree=$(git -C "$dir" write-tree)
  git -C "$dir" update-ref refs/heads/main "$(git -C "$dir" commit-tree -m 'the working tree' "$tree")"
}

# A GitHub token in the format gitleaks knows (ghp_ and 36 letters or digits), made at run time so that no file in
# this repository holds one.
fake_token() {
  python3 -I -c 'import secrets, string
print("ghp" "_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36)))'
}

# plant_secret <tree|history> <the error, in words>: a key in a new file that Git does not track yet, or in a commit
# on another branch that the working tree never had; the secret scan must report it in that place.
plant_secret() {
  local where=$1 what=$2 dir blob tree expected
  n=$((n + 1))
  dir="$base/$n-secrets"
  git_copy "$dir"
  if [[ $where == tree ]]; then
    echo "token = $(fake_token)" >"$dir/notes.txt"
    expected='finding\(s\) in the working tree'
  else
    blob=$(git -C "$dir" hash-object -w --stdin <<<"token = $(fake_token)")
    tree=$({ git -C "$dir" ls-tree main; printf '100644 blob %s\tnotes.txt\n' "$blob"; } | git -C "$dir" mktree)
    git -C "$dir" update-ref refs/heads/planted "$(git -C "$dir" commit-tree -p main -m 'a key' "$tree")"
    expected='finding\(s\) in the Git history'
  fi
  verdict secrets "$what" "$expected" "$dir/scripts/secret-scan.sh"
  rm -rf "$dir"
}

log "the unmodified copy passes every check"
copy "$base/clean"
"$base/clean/scripts/lint.sh" >"$base/clean.log" 2>&1 || { cat "$base/clean.log"; die "the unmodified copy fails"; }
grep -E '^==> [0-9]+ checks passed' "$base/clean.log" | sed 's/^==> /    /'
rm -rf "$base/clean"
git_copy "$base/clean"
"$base/clean/scripts/secret-scan.sh" >"$base/clean.log" 2>&1 ||
  { cat "$base/clean.log"; die "the unmodified copy fails the secret scan"; }
echo "    and the secret scan"
rm -rf "$base/clean"

log "one planted error per copy; each must make its check fail"
plant yamllint deploy/app/namespace.yaml 'kind: Namespace' $'kind: Namespace\nkind: Namespace' \
  'duplication of key "kind"' 'a key given twice in a manifest'
plant pins deploy/app/loadgen.yaml 'image: slo-demo:0.2.0' 'image: slo-demo:latest' \
  'is not pinned by digest' 'an image by tag, not by digest'
plant pins .github/workflows/ci.yaml 'actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1' 'actions/checkout@v7' \
  'is not pinned to a commit' 'an action by tag, not by commit'
plant kubeconform deploy/app/slo-demo.yaml 'readinessProbe:' 'readynessProbe:' \
  "additional properties 'readynessProbe' not allowed" 'a misspelled field in a Deployment'
plant prometheus deploy/helm/prometheus.yaml 'scrape_timeout: 10s' 'scrape_timeout: 20s' \
  'scrape timeout greater than scrape interval' 'a scrape timeout longer than the scrape interval'
plant slo rules/slo-demo-slos.rules.yml '(14.4 * 0.005)' '(14.4 * 0.05)' \
  'is not what Sloth generates' 'a hand edit in a generated rule file'
plant slo slo/slo-demo.yml 'summary: The slo-demo service is spending its availability' \
  'summary: The service is spending its availability' \
  'is not what Sloth generates' 'a spec changed without regenerating its rules'
plant slo slo/live-x60/slo-demo-x60.yml 'objective: 99.5' 'objective: 99.9' \
  'objective 99.9 differs' 'the live (x60) spec drifting from the production SLO'
plant rules rules/slo-demo.rules.yml 'sum by (status_class) (rate(' 'sum by (status_class (rate(' \
  'could not parse expression' 'broken PromQL in a recording rule'
plant rules rules/tests/slo-demo.test.yml 'value: 19' 'value: 18' \
  'FAILED' 'a wrong expected value in a rule unit test'
plant rules rules/tests/slo-demo-slos-pages.test.yml 'eval_time: 6h44m' 'eval_time: 6h34m' \
  'FAILED' 'a page expected 10 minutes before the burn rate reaches its threshold'
plant rules rules/tests/slo-demo-slos-x60.test.yml '  - sloth-slo-sli-recordings-slo-demo-x60-requests-latency' '' \
  'group_eval_order does not list' 'a rule group left out of a test'"'"'s evaluation order'
plant alertmanager deploy/helm/prometheus.yaml 'receiver: "null"' 'receiver: nobody' \
  'undefined receiver "nobody"' 'a route to a receiver that does not exist'
plant alertmanager deploy/helm/prometheus.yaml "matchers: ['severity=\"page\"']" "matchers: ['severity=\"pager\"']" \
  "goes to receiver 'null', not page" 'page alerts falling through to the receiver with no integrations'
plant alertmanager deploy/helm/prometheus.yaml 'alert-log.monitoring.svc:8080/page' 'alert-log.monitoring.svc:8081/page' \
  'port 8081 does not match the alert-log Service' 'the page receiver posting to the wrong port'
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
plant unit app/slo_demo/alertlog.py '"status": alert.get("status", notification.get("status", "")),' \
  '"status": notification.get("status", ""),' \
  'FAILED' 'the alert log giving every alert the status of the whole notification'
plant_secret tree 'a key in a new file, not yet committed'
plant_secret history 'a key committed on another branch, never in the working tree'

if (( ${#missed[@]} )); then
  log "${#missed[@]} of $n planted errors were not caught"
  printf '    %s\n' "${missed[@]}"
  exit 1
fi
log "all $n planted errors caught"
