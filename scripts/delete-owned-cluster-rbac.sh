#!/usr/bin/env bash
# Delete a ClusterRoleBinding and its same-named ClusterRole only when the
# binding grants them solely to ServiceAccounts in the given namespace.
# Cluster-scoped names can be shared by other installations on the cluster.
set -euo pipefail

NAME="${1:?Usage: $0 <name> <owner-namespace>}"
OWNER="${2:?Usage: $0 <name> <owner-namespace>}"

binding=$(oc get clusterrolebinding "$NAME" --ignore-not-found -o name)
if [[ -z "$binding" ]]; then
  role=$(oc get clusterrole "$NAME" --ignore-not-found -o name)
  if [[ -n "$role" ]]; then
    echo "SKIP: ClusterRole $NAME has no ClusterRoleBinding to show who owns it." \
      "Delete it manually if it belongs to this installation."
  fi
  exit 0
fi

subjects=$(oc get clusterrolebinding "$NAME" --ignore-not-found \
  -o jsonpath='{range .subjects[*]}{.kind}:{.namespace}{"\n"}{end}')
if [[ -z "$subjects" ]] || grep -qvxF "ServiceAccount:${OWNER}" <<<"$subjects"; then
  echo "SKIP: ClusterRoleBinding $NAME is not used only by namespace ${OWNER}; leaving it in place."
  exit 0
fi

role_ref=$(oc get clusterrolebinding "$NAME" -o jsonpath='{.roleRef.name}')
# The role goes first: if this is interrupted, the binding still shows ownership.
if [[ "$role_ref" == "$NAME" ]]; then
  oc delete clusterrole "$NAME" --ignore-not-found
fi
oc delete clusterrolebinding "$NAME" --ignore-not-found
