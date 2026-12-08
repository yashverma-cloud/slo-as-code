#!/usr/bin/env bash
# Deletes the kind cluster and everything in it. The downloaded tools, charts and the service image stay.
source "$(dirname "$0")/lib.sh"
scripts/tools.sh kind

start=$SECONDS
if cluster_exists; then
  kind delete cluster --name "$CLUSTER" --kubeconfig "$KUBECONFIG"
  echo "deleted in $((SECONDS - start))s"
else
  echo "no cluster named $CLUSTER"
fi
