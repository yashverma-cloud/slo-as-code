#!/usr/bin/env bash
# Generates the SLO rules: Sloth turns each spec in slo/ into a file of Prometheus recording and alerting rules in
# rules/. The generated files are committed; scripts/lint.sh regenerates them into a scratch folder and fails if they
# differ, so a spec and its rules cannot drift apart.
# Usage: scripts/slo.sh generate [dir]   write the rule files into dir (default: rules/)
#        scripts/slo.sh specs            list the specs and the rule file each becomes
source "$(dirname "$0")/lib.sh"

# Each line: <spec> <rule file> [extra sloth generate flags]. The x60 spec has its own alert windows (time x60).
SPECS="slo/slo-demo.yml slo-demo-slos.rules.yml
slo/live-x60/slo-demo-x60.yml slo-demo-slos-x60.rules.yml --slo-period-windows-path=slo/live-x60/windows --default-slo-period=12h"

generate() {
  local out=$1 spec file flags
  mkdir -p "$out"
  while read -r spec file flags; do
    # shellcheck disable=SC2086  # flags are separate words
    sloth generate --no-log --input "$spec" --out "$out/$file" $flags \
      || die "sloth could not generate $file from $spec"
    echo "    $spec -> $out/$file"
  done <<<"$SPECS"
}

case ${1:-} in
  generate) generate "${2:-rules}" ;;
  specs) echo "$SPECS" ;;
  *) die "usage: scripts/slo.sh generate [dir] | specs" ;;
esac
