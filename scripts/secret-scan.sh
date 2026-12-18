#!/usr/bin/env bash
# Scans for keys and tokens with the pinned gitleaks: every commit on every branch and tag the clone has, then the
# working tree (tracked files and new files Git does not ignore; bin/, .cache/, .kube/ and .venv/ are ignored).
# Fails on any finding (printed redacted), on a shallow clone (it hides most of the history), and when a scan read
# nothing, so that a pass means something was scanned. scripts/selftest.sh plants a key on another branch and one in
# a new file; this script must catch both.
# Usage: scripts/secret-scan.sh   (make secret-scan installs gitleaks first)
source "$(dirname "$0")/lib.sh"

# scan <what> <gitleaks arguments...>: runs gitleaks and prints its report; fails on a finding, an error or an empty
# scan.
scan() {
  local what=$1 out status=0 found
  shift
  out=$(gitleaks "$@" --redact --no-banner --no-color --verbose 2>&1) || status=$?
  sed 's/^/    /' <<<"$out"
  found=$(grep -oE 'leaks found: [0-9]+' <<<"$out" | grep -oE '[0-9]+$' || true)
  [[ -z "$found" ]] || die "gitleaks: $found finding(s) in $what"
  ((status == 0)) || die "gitleaks failed on $what (exit $status)"
  grep -qE 'scanned ~[1-9][0-9]* bytes' <<<"$out" || die "gitleaks scanned nothing in $what"
}

[[ "$(git rev-parse --is-shallow-repository)" == false ]] ||
  die "a shallow clone hides most of the history: fetch all of it (git fetch --unshallow; in CI, fetch-depth: 0)"

log "gitleaks ${GITLEAKS_VERSION}: every commit on every branch and tag ($(git rev-list --all --no-merges --count), merges aside)"
scan "the Git history" git --log-opts=--all .

log "gitleaks ${GITLEAKS_VERSION}: the working tree"
tree=$(mktemp -d)
trap 'rm -rf "$tree"' EXIT
git ls-files -z --cached --others --exclude-standard |
  while IFS= read -r -d '' file; do
    if [[ -f "$file" && ! -L "$file" ]]; then printf '%s\0' "$file"; fi
  done |
  xargs -0r cp --parents -t "$tree"
scan "the working tree" dir "$tree"
echo "    no secrets found"
