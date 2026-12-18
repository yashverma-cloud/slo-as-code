#!/usr/bin/env bash
# Downloads the pinned CLI tools into ./bin and checks every download against its sha256 in versions.env.
# yamllint goes into a local virtualenv (.venv). Nothing is installed outside this folder; no sudo.
# Usage: scripts/tools.sh [tool...]   (no arguments: all of them; see the list at the bottom)
source "$(dirname "$0")/lib.sh"

[[ "$(uname -s)/$(uname -m)" == "Linux/x86_64" ]] || die "the pinned checksums are for Linux x86_64 (WSL2 included)"
mkdir -p "$TOOLS_DIR"

# get_tool <name> <version> <url> <sha256> [file inside the .tar.gz]
get_tool() {
  local name=$1 version=$2 url=$3 sum=$4 member=${5:-} tmp
  [[ -x "$TOOLS_DIR/$name" && -f "$TOOLS_DIR/.$name-$version" ]] && return 0
  tmp=$(mktemp -d)
  curl -fsSL --retry 3 -o "$tmp/download" "$url"
  echo "$sum  $tmp/download" | sha256sum --check --quiet - || die "sha256 mismatch for $url"
  if [[ -z "$member" ]]; then
    mv "$tmp/download" "$TOOLS_DIR/$name"
  else
    tar -xzf "$tmp/download" -C "$tmp" "$member"
    mv "$tmp/$member" "$TOOLS_DIR/$name"
  fi
  chmod +x "$TOOLS_DIR/$name"
  rm -rf "$tmp" "$TOOLS_DIR/.$name-"*
  touch "$TOOLS_DIR/.$name-$version"
  echo "installed $name $version"
}

# get_pip_tool <name> <version>: installs a Python CLI into .venv and links it into ./bin
get_pip_tool() {
  local name=$1 version=$2
  [[ -x "$TOOLS_DIR/$name" && -f "$TOOLS_DIR/.$name-$version" ]] && return 0
  [[ -x .venv/bin/python ]] || python3 -m venv .venv
  .venv/bin/pip install --quiet --disable-pip-version-check "$name==$version"
  ln -sf "../.venv/bin/$name" "$TOOLS_DIR/$name"
  rm -f "$TOOLS_DIR/.$name-"*
  touch "$TOOLS_DIR/.$name-$version"
  echo "installed $name $version"
}

gh_release=https://github.com
tools=("$@")
(( ${#tools[@]} )) || tools=(kind kubectl helm kubeconform yamllint promtool amtool otelcol sloth gitleaks)
for tool in "${tools[@]}"; do
  case $tool in
    kind) get_tool kind "$KIND_VERSION" \
      "$gh_release/kubernetes-sigs/kind/releases/download/$KIND_VERSION/kind-linux-amd64" "$KIND_SHA256" ;;
    kubectl) get_tool kubectl "$KUBECTL_VERSION" \
      "https://dl.k8s.io/release/$KUBECTL_VERSION/bin/linux/amd64/kubectl" "$KUBECTL_SHA256" ;;
    helm) get_tool helm "$HELM_VERSION" \
      "https://get.helm.sh/helm-$HELM_VERSION-linux-amd64.tar.gz" "$HELM_SHA256" linux-amd64/helm ;;
    kubeconform) get_tool kubeconform "$KUBECONFORM_VERSION" \
      "$gh_release/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION/kubeconform-linux-amd64.tar.gz" \
      "$KUBECONFORM_SHA256" kubeconform ;;
    yamllint) get_pip_tool yamllint "$YAMLLINT_VERSION" ;;
    promtool) get_tool promtool "$PROMETHEUS_VERSION" \
      "$gh_release/prometheus/prometheus/releases/download/$PROMETHEUS_VERSION/prometheus-${PROMETHEUS_VERSION#v}.linux-amd64.tar.gz" \
      "$PROMETHEUS_SHA256" "prometheus-${PROMETHEUS_VERSION#v}.linux-amd64/promtool" ;;
    amtool) get_tool amtool "$ALERTMANAGER_VERSION" \
      "$gh_release/prometheus/alertmanager/releases/download/$ALERTMANAGER_VERSION/alertmanager-${ALERTMANAGER_VERSION#v}.linux-amd64.tar.gz" \
      "$ALERTMANAGER_SHA256" "alertmanager-${ALERTMANAGER_VERSION#v}.linux-amd64/amtool" ;;
    otelcol) get_tool otelcol "$OTELCOL_VERSION" \
      "$gh_release/open-telemetry/opentelemetry-collector-releases/releases/download/v$OTELCOL_VERSION/otelcol_${OTELCOL_VERSION}_linux_amd64.tar.gz" \
      "$OTELCOL_SHA256" otelcol ;;
    sloth) get_tool sloth "$SLOTH_VERSION" \
      "$gh_release/slok/sloth/releases/download/$SLOTH_VERSION/sloth-linux-amd64" "$SLOTH_SHA256" ;;
    gitleaks) get_tool gitleaks "$GITLEAKS_VERSION" \
      "$gh_release/gitleaks/gitleaks/releases/download/$GITLEAKS_VERSION/gitleaks_${GITLEAKS_VERSION#v}_linux_x64.tar.gz" \
      "$GITLEAKS_SHA256" gitleaks ;;
    *) die "unknown tool: $tool" ;;
  esac
done
