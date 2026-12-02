#!/usr/bin/env bash
# Install the quickstart from inside the cluster by running `make deploy`.
# Configuration comes from the Job environment (see templates/job.yaml).
set -euo pipefail

log() { printf '\n=== %s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

WORK="${HOME:?}"
BIN="${WORK}/bin"
SRC="${WORK}/src"
mkdir -p "${BIN}"
export PATH="${BIN}:${PATH}"

# ── Client tools ──────────────────────────────────────────────────
fetch_tool() {
  local url="$1" sha="$2" member="$3" archive="${WORK}/download.tar.gz"
  curl --fail --silent --show-error --location --retry 5 -o "${archive}" "${url}"
  echo "${sha}  ${archive}" | sha256sum --check --quiet
  tar -xzf "${archive}" -C "${WORK}" "${member}"
  install -m 0755 "${WORK}/${member}" "${BIN}/$(basename "${member}")"
  rm -f "${archive}"
}

log "Installing oc and helm"
fetch_tool "${OC_URL}" "${OC_SHA256}" oc
fetch_tool "${HELM_URL}" "${HELM_SHA256}" linux-amd64/helm

# The Makefile and its scripts expect a current context.
SA_DIR=/var/run/secrets/kubernetes.io/serviceaccount
export KUBECONFIG="${WORK}/kubeconfig"
cat >"${KUBECONFIG}" <<EOF
apiVersion: v1
kind: Config
clusters:
  - name: in-cluster
    cluster:
      server: https://kubernetes.default.svc
      certificate-authority: ${SA_DIR}/ca.crt
users:
  - name: installer
    user:
      tokenFile: ${SA_DIR}/token
contexts:
  - name: in-cluster
    context:
      cluster: in-cluster
      user: installer
current-context: in-cluster
EOF

# ── Prerequisites ─────────────────────────────────────────────────
# Most volumes use the default storage class. The Kafka chart hardcodes
# gp3-csi, so always pass it a class that exists on this cluster.
default_storage_class=$(oc get storageclass -o jsonpath='{range .items[?(@.metadata.annotations.storageclass\.kubernetes\.io/is-default-class=="true")]}{.metadata.name}{"\n"}{end}' | head -n 1)
[[ -n "${default_storage_class}" ]] ||
  fail "No default storage class. Mark one as default, then sync the field-content Application again."
kafka_storage_class="${KAFKA_STORAGE_CLASS:-${default_storage_class}}"
oc get storageclass "${kafka_storage_class}" >/dev/null 2>&1 ||
  fail "Storage class '${kafka_storage_class}' (app.kafkaStorageClass) not found."
echo "Kafka storage class: ${kafka_storage_class}"

# ── Source ────────────────────────────────────────────────────────
# Prefer a branch or tag. A raw commit SHA works on GitHub (allowAnySHA1InWant)
# but fails on hosts that only advertise refs (common GitLab/Gitea defaults).
log "Cloning ${REPO_URL} at ${REPO_REVISION}"
rm -rf "${SRC}"
git init --quiet "${SRC}"
git -C "${SRC}" fetch --quiet --depth 1 "${REPO_URL}" "${REPO_REVISION}"
git -C "${SRC}" checkout --quiet FETCH_HEAD
cd "${SRC}"

# ── ADNR_LLM_URL must be an OpenAI-compatible base ending in /v1 ──
ADNR_LLM_URL="${ADNR_LLM_URL%/}"
[[ "${ADNR_LLM_URL}" == */v1 ]] || ADNR_LLM_URL="${ADNR_LLM_URL}/v1"
export ADNR_LLM_URL ADNR_LLM_ID ADNR_LLM_TOKEN

enable_ran=false
if [[ -n "${RAN_DETECT_URL}" && -n "${RAN_CLASSIFY_URL}" ]]; then
  enable_ran=true
  export ADNR_DETECT_INFERENCE_URL="${RAN_DETECT_URL}"
  export ADNR_CLASSIFY_INFERENCE_URL="${RAN_CLASSIFY_URL}"
  export ADNR_DETECT_TOKEN ADNR_CLASSIFY_TOKEN
fi

# ── Deploy ────────────────────────────────────────────────────────
# Real AAP + Lightspeed only. Wait for the bootstrap Job to publish
# adnr-aap-access, then make deploy against the controller. ServiceNow
# stays mocked.
export NAMESPACE="${APP_NAMESPACE}"
export EDGE_NAMESPACE="${APP_EDGE_NAMESPACE}"
export FRONTEND_AUTH_ENABLED="${APP_FRONTEND_AUTH}"
export CLUSTER_COUNT=1
export EDGE_GITOPS=helm
export EDGE_HEALER_ENABLED=false
export ENABLE_NETWORK_REMEDIATION=true
export ENABLE_TELCO_ORAN="${enable_ran}"
export ENABLE_SERVICENOW_MOCK=true
export ENABLE_LOKISTACK=false
export GITOPS_REPO_URL="${REPO_URL}"
export GITOPS_REVISION="${REPO_REVISION}"
export CLUSTER_RESOURCE_PREFIX="${APP_CLUSTER_RESOURCE_PREFIX}"
# Empty keeps the Makefile defaults.
if [[ -n "${APP_IMAGE_REGISTRY}" ]]; then export REGISTRY="${APP_IMAGE_REGISTRY}"; fi
if [[ -n "${APP_IMAGE_VERSION}" ]]; then export VERSION="${APP_IMAGE_VERSION}"; fi

[[ -n "${AAP_URL}" ]] || fail "AAP_URL is required (HTTPS controller gateway)."
[[ -n "${DEPLOYER_DOMAIN}" ]] || fail "DEPLOYER_DOMAIN is required for the Lightspeed Route."
log "Waiting for AAP bootstrap to publish adnr-aap-access"
token=""
for _ in $(seq 1 90); do
  token=$(oc get secret adnr-aap-access -n "${NAMESPACE}" -o jsonpath='{.data.AAP_TOKEN}' 2>/dev/null || true)
  [[ -n "${token}" ]] && break
  sleep 10
done
[[ -n "${token}" ]] || fail "AAP bootstrap did not publish AAP_TOKEN in ${NAMESPACE}/adnr-aap-access."
export ENABLE_AAP_MOCK=false
export AAP_SECRET_NAME=adnr-aap-access
export AAP_URL
export ENABLE_LIGHTSPEED=true
export LIGHTSPEED_URL="https://adnr-lightspeed.${DEPLOYER_DOMAIN}/v1/query"
export LIGHTSPEED_VERIFY_SSL=true
export ENABLE_CPU_DEMO=true

# The Makefile appends HELM_EXTRA_ARGS last, so these override its settings.
# The S4 Route would publish the object store, which holds the runbooks, behind
# the chart's default password. The external Kafka Route only serves log
# forwarding, which is disabled. Services inside the cluster need neither.
# Llama Stack runs as a plain Deployment, so no operator or OpenShift AI is
# needed (OpenShift AI 3.6 dropped the operator). fullnameOverride keeps the
# Service name the application expects.
export HELM_EXTRA_ARGS="--set llama-stack.managedByOperator=false --set llama-stack.fullnameOverride=llamastack-service --set s4.route.enabled=false --set kafka.kafka.externalRoute.enabled=false --set-string kafka.kafka.storage.storageClass=${kafka_storage_class}"

# An attempt killed mid-operation (Job deadline, eviction) leaves its Helm
# release pending, and every later upgrade then fails with "another operation is
# in progress". This Job is the only intended Helm client.
#
# pending-upgrade: drop only that revision's secret so the prior successful
# revision remains and helm upgrade --install can continue.
# pending-install: resources may already exist with Helm ownership labels, so
# uninstall the partial release instead of orphaning them.
recover_release() {
  local release="$1" namespace="$2" history status revision rc=0
  history=$(helm history "${release}" -n "${namespace}" --max 1 -o json 2>/dev/null) || rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    echo "helm history ${release} -n ${namespace} exited ${rc}; skipping recovery (missing release or API error)"
    return 0
  fi
  read -r status revision < <(python3 -c 'import json, sys
last = json.load(sys.stdin)[-1]
status = last["status"]
print(status, last["revision"] if status.startswith("pending-") else "")' <<<"${history}")
  case "${status}" in
    pending-install)
      echo "Release ${release} in ${namespace} is stuck at pending-install revision ${revision}; uninstalling"
      helm uninstall "${release}" -n "${namespace}" --wait
      ;;
    pending-upgrade)
      echo "Release ${release} in ${namespace} is stuck at pending-upgrade revision ${revision}; removing that record"
      oc delete secret "sh.helm.release.v1.${release}.v${revision}" -n "${namespace}"
      ;;
  esac
}

log "Checking for interrupted Helm releases"
recover_release hub "${NAMESPACE}"
recover_release adnr-edge "${EDGE_NAMESPACE}"

log "Running make deploy (RAN enabled: ${enable_ran}; real AAP)"
# --silent keeps make from echoing commands that contain the model token.
make --silent deploy

# ── Report access details to RHDP ─────────────────────────────────
route_url() {
  local host
  host=$(oc get route "$1" -n "${NAMESPACE}" -o jsonpath='{.spec.host}')
  [[ -n "${host}" ]] || fail "route $1 has no host"
  printf 'https://%s' "${host}"
}

log "Publishing user info"
info_args=(
  --from-literal=demo_title="AI-Driven Network Remediation"
  --from-literal=network_dashboard_url="$(route_url hub-frontend)"
  --from-literal=app_namespace="${NAMESPACE}"
  --from-literal=edge_namespace="${EDGE_NAMESPACE}"
)
if [[ "${enable_ran}" == "true" ]]; then
  info_args+=(--from-literal=ran_dashboard_url="$(route_url hub-ran-frontend)")
fi
info_args+=(--from-literal=aap_console_secret=adnr-aap-console)
info_args+=(--from-literal=aap_url="${AAP_URL}")
oc create configmap adnr-userinfo -n "${NAMESPACE}" "${info_args[@]}" \
  --dry-run=client -o yaml |
  oc label --local -f - demo.redhat.com/userinfo= \
    demo.redhat.com/application=ai-driven-network-remediation -o yaml |
  oc apply -f -

log "Installation complete"
