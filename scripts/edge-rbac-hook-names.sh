#!/usr/bin/env bash
# Print ClusterRoleBinding names for the network chart's edge-rbac setup hooks.
# The chart names them <network.fullname>-edge-rbac-<namespace>, so a custom
# fullnameOverride is not "hub-edge-rbac-<namespace>".
set -euo pipefail

RELEASE="${1:?Usage: $0 <helm-release> <namespace>}"
NAMESPACE="${2:?Usage: $0 <helm-release> <namespace>}"

if ! helm status "${RELEASE}" -n "${NAMESPACE}" >/dev/null 2>&1; then
  exit 0
fi

helm get hooks "${RELEASE}" -n "${NAMESPACE}" 2>/dev/null | awk -v ns="${NAMESPACE}" '
  $1 == "kind:" && $2 == "ClusterRoleBinding" { want = 1; next }
  want && $1 == "name:" {
    name = $2
    suffix = "-edge-rbac-" ns
    if (length(name) >= length(suffix) && substr(name, length(name) - length(suffix) + 1) == suffix) {
      print name
    }
    want = 0
  }
'
