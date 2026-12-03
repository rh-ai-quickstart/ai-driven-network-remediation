#!/usr/bin/env bash
# Refuse a hub install that would reuse another installation's EDGE_NAMESPACE.
# The edge MCP ServiceAccount/token live in EDGE_NAMESPACE; helm-uninstall deletes
# that namespace. Two hubs sharing the default dark-noc-edge therefore break each
# other on teardown. Reinstall of the same hub (kubeconfig already present) is OK.
set -euo pipefail

EDGE_NAMESPACE="${1:?Usage: $0 <edge-namespace> <hub-namespace>}"
HUB_NAMESPACE="${2:?Usage: $0 <edge-namespace> <hub-namespace>}"

# CI sets SKIP_OC_CHECK for offline template tests. Still enforce when a fake
# cluster is driving oc (FAKE_CLUSTER), otherwise those tests would be no-ops.
if [[ -n "${SKIP_OC_CHECK:-}" && -z "${FAKE_CLUSTER:-}" ]]; then
  exit 0
fi

if ! oc get serviceaccount noc-openshift-mcp -n "${EDGE_NAMESPACE}" \
  --ignore-not-found -o name | grep -q .; then
  exit 0
fi

if oc get secret noc-openshift-edge-kubeconfig -n "${HUB_NAMESPACE}" \
  --ignore-not-found -o name | grep -q .; then
  exit 0
fi

echo "ERROR: EDGE_NAMESPACE=${EDGE_NAMESPACE} already has the noc-openshift-mcp" \
  "ServiceAccount, but namespace ${HUB_NAMESPACE} has no noc-openshift-edge-kubeconfig."
echo "Another hub installation likely owns this edge. Set a dedicated EDGE_NAMESPACE" \
  "for this hub (make ... EDGE_NAMESPACE=<unique>), or tear down the other" \
  "installation first."
exit 1
