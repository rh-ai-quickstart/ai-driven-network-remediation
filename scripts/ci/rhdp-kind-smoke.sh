#!/usr/bin/env bash
# Kind/DinD coverage of the Dedicated FSC make-deploy path.
#
# Kind has no AAP controller or OpenShift Routes, so this uses AAP mock and
# skips Lightspeed while keeping the RHDP Helm overrides install.sh would pass
# (Llama Stack Deployment, aapCredential off, no S4/Kafka Routes).
#
# Usage (after Kind cluster + local images exist):
#   bash scripts/ci/rhdp-kind-smoke.sh          # install + assert
#   bash scripts/ci/rhdp-kind-smoke.sh install   # helm-install only
#   bash scripts/ci/rhdp-kind-smoke.sh assert    # post-deploy checks only
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${ROOT}"

log() { printf '\n=== %s\n' "$*"; }

STORAGE_CLASS="${STORAGE_CLASS:-standard}"
REGISTRY="${REGISTRY:-localhost:5001}"
VERSION="${VERSION:-0.1.5}"
MODE="${1:-all}"

rhdp_helm_install() {
  log "Helm install with RHDP-shaped overrides (FSC installer contract)"
  # shellcheck disable=SC2086
  make helm-install \
    REGISTRY="${REGISTRY}" \
    VERSION="${VERSION}" \
    ROUTES_ENABLED=false \
    ENABLE_KAFKA_UI=false \
    ENABLE_NETWORK_REMEDIATION=true \
    ENABLE_TELCO_ORAN=false \
    ENABLE_AAP_MOCK=true \
    ENABLE_SERVICENOW_MOCK=true \
    ENABLE_LIGHTSPEED=false \
    ENABLE_CPU_DEMO=true \
    ENABLE_LOKISTACK=false \
    AUTO_INGEST_ON_STARTUP=false \
    CLUSTER_COUNT=1 \
    EDGE_GITOPS=helm \
    FRONTEND_AUTH_ENABLED=false \
    EDGE_HEALER_ENABLED=false \
    HELM_EXTRA_ARGS="\
      --set llama-stack.managedByOperator=false \
      --set llama-stack.fullnameOverride=llamastack-service \
      --set s4.route.enabled=false \
      --set kafka.kafka.externalRoute.enabled=false \
      --set-string kafka.kafka.storage.storageClass=${STORAGE_CLASS} \
      --set network.aapCredential.enabled=false \
      --set waitImage=curlimages/curl:8.14.1 \
      --set network.waitImage=curlimages/curl:8.14.1 \
      --set network.mcpSecrets.openshift.create=true \
      --set-file network.mcpSecrets.openshift.kubeconfig=/tmp/edge-kubeconfig \
      --set network.mcp-servers.mcp-servers.noc-lokistack.enabled=false \
      --set kafka.kafka.storage.size=256Mi \
      --set kafka.kafka.retention.hours=1 \
      --set kafka.kafka.resources.requests.cpu=100m \
      --set kafka.kafka.resources.requests.memory=256Mi \
      --set kafka.kafka.resources.limits.cpu=500m \
      --set kafka.kafka.resources.limits.memory=512Mi \
      --set-string kafka.kafka.jvmHeapOpts='-Xmx384m -Xms256m'"
}

rhdp_assert() {
  log "Wait for RHDP-critical workloads"
  oc wait --for=condition=available "deployment/llamastack-service" -n hub --timeout=300s
  oc wait --for=condition=available "deployment/aap-mock" -n hub --timeout=180s
  oc wait --for=condition=available "deployment/hub-agent-service" -n hub --timeout=300s
  oc wait --for=condition=available "deployment/hub-frontend" -n hub --timeout=180s
  oc wait --for=condition=available "deployment/edge-nginx" -n dark-noc-edge --timeout=180s

  log "Assert RHDP contract on the live Kind cluster"
  # Llama Stack must be a Deployment (not only a LlamaStackDistribution operator path).
  oc get deploy llamastack-service -n hub >/dev/null
  # Seat provision owns AAP templates; the org-1 credential hook must stay off.
  if oc get job -n hub -o name 2>/dev/null | grep -q 'aap-credential'; then
    echo "ERROR: network.aapCredential Job present; RHDP must set aapCredential.enabled=false" >&2
    oc get job -n hub | grep aap-credential || true
    exit 1
  fi
  # Mock AAP stands in for the real controller on Kind.
  oc get deploy aap-mock -n hub >/dev/null

  log "RHDP Kind smoke passed"
}

case "${MODE}" in
  install) rhdp_helm_install ;;
  assert) rhdp_assert ;;
  all)
    rhdp_helm_install
    rhdp_assert
    ;;
  *)
    echo "usage: $0 [all|install|assert]" >&2
    exit 2
    ;;
esac
