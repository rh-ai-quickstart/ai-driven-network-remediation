#!/usr/bin/env bash
# Tier 2: let a real Argo CD compare the Shared RHDP FSC seat Applications on Kind.
#
# Kind has no OpenShift, AAP or OpenShift AI, so this does not wait for workloads. It
# applies the parent chart's AppProjects and Applications against stub CRDs and asserts
# that Argo CD generated and compared every seat Application without conditions such as
# RepeatedResourceWarning (#244). Then it dumps the objects Argo rendered and runs the
# same object contract as the offline tier.
#
#   make rhdp-kind-argo                          # create cluster, run, keep cluster
#   KEEP_CLUSTER=0 make rhdp-kind-argo         # delete the cluster afterwards
#   SEATS=2 ARGOCD_VERSION=v2.14.11 CLUSTER=rhdp-argo REVISION=HEAD
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
cd "${ROOT}"
TESTS="${ROOT}/deploy/rhdp/tests"
CLUSTER="${CLUSTER:-rhdp-argo}"
SEATS="${SEATS:-2}"
ARGOCD_VERSION="${ARGOCD_VERSION:-v2.14.11}"
NS=openshift-gitops
GIT_NS=rhdp-git
WORK="$(mktemp -d)"
KEEP_CLUSTER="${KEEP_CLUSTER:-1}"
log() { printf '\n=== %s\n' "$*"; }
cleanup() { rm -rf "${WORK}"; [[ "${KEEP_CLUSTER}" == 1 ]] || kind delete cluster --name "${CLUSTER}" >/dev/null 2>&1 || true; }
diagnose() {
  echo "=== FAILED: cluster diagnostics" >&2
  kubectl get pods -A 2>&1 | tail -30 >&2 || true
  # A crash-looping kube-proxy/coredns ("too many open files") means the host inotify limit, not the chart.
  kubectl -n kube-system logs -l k8s-app=kube-proxy --tail=3 2>&1 | cut -c1-300 >&2 || true
  kubectl -n "${NS}" get applications.argoproj.io -o custom-columns=NAME:.metadata.name,SYNC:.status.sync.status,CONDITIONS:.status.conditions[*].message 2>&1 | cut -c1-400 >&2 || true
}
trap diagnose ERR
trap cleanup EXIT
set -o errtrace

log "Kind cluster ${CLUSTER}"
kind get clusters 2>/dev/null | grep -qx "${CLUSTER}" || kind create cluster --name "${CLUSTER}" --wait 120s
kubectl config use-context "kind-${CLUSTER}" >/dev/null

log "Argo CD core ${ARGOCD_VERSION} in ${NS}"
kubectl create namespace "${NS}" --dry-run=client -o yaml | kubectl apply -f -
curl -fsSL "https://raw.githubusercontent.com/argoproj/argo-cd/${ARGOCD_VERSION}/manifests/core-install.yaml" \
  | sed "s/namespace: argocd/namespace: ${NS}/" | kubectl apply -n "${NS}" --server-side --force-conflicts -f -
# The GPG key watcher opens inotify instances (hosts default to 128) and the repo
# server crashloops with "too many open files"; nothing here verifies GPG signatures.
kubectl -n "${NS}" set env deployment/argocd-repo-server ARGOCD_GPG_ENABLED=false
kubectl -n "${NS}" rollout status statefulset/argocd-application-controller --timeout=480s
kubectl -n "${NS}" rollout status deployment/argocd-repo-server --timeout=480s

log "In-cluster git server for this checkout (HEAD)"
git clone --quiet --bare "${ROOT}" "${WORK}/repo.git"
# Always publish the checkout under its own branch (detached HEADs and PR merge refs have none).
git -C "${WORK}/repo.git" update-ref refs/heads/rhdp-ci "$(git -C "${ROOT}" rev-parse HEAD)"
kubectl create namespace "${GIT_NS}" --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "${GIT_NS}" apply -f - <<YAML
apiVersion: v1
kind: Pod
metadata: {name: git, labels: {app: git}}
spec:
  containers:
    - name: git
      image: alpine:3.21
      command: [sh, -c]
      args:
        - |
          apk add --no-cache git git-daemon >/dev/null
          git config --global --add safe.directory '*'
          exec git daemon --base-path=/srv --export-all --reuseaddr --verbose
      ports: [{containerPort: 9418}]
      readinessProbe: {tcpSocket: {port: 9418}, periodSeconds: 2}
      volumeMounts: [{name: repo, mountPath: /srv}]
  volumes: [{name: repo, emptyDir: {}}]
---
apiVersion: v1
kind: Service
metadata: {name: git}
spec: {selector: {app: git}, ports: [{port: 9418}]}
YAML
kubectl -n "${GIT_NS}" wait --for=condition=Ready pod/git --timeout=120s
kubectl -n "${GIT_NS}" cp "${WORK}/repo.git" git:/srv/repo.git

log "Render the parent chart for ${SEATS} seats"
BRANCH=rhdp-ci
python3 - "${SEATS}" "${BRANCH}" "${WORK}" <<'PY'
import sys, yaml
seats, branch, work = int(sys.argv[1]), sys.argv[2], sys.argv[3]
order = yaml.safe_load(open("deploy/rhdp/pilot.example.yaml"))
order.pop("multi_user", None)
order["user"]["count"] = seats
order["gitops"].update(repoURL="git://git.rhdp-git.svc.cluster.local/repo.git", revision=branch)
for key in ("repoURL", "revision"):
    order.get("quickstart", {}).pop(key, None)
yaml.safe_dump(order, open(f"{work}/order.yaml", "w"))
PY
helm template field-content deploy/rhdp -n "${NS}" -f "${WORK}/order.yaml" > "${WORK}/parent.yaml"

log "Stub CRDs for the OpenShift, AAP and OpenShift AI kinds"
python3 "${TESTS}/kind/stub_crds.py" \
  route.openshift.io/v1/Route serving.kserve.io/v1beta1/InferenceService \
  monitoring.coreos.com/v1/ServiceMonitor < "${WORK}/parent.yaml" | kubectl apply -f -

log "Apply the parent chart's seat objects (hook Jobs need real operators, so they are skipped)"
python3 - "${WORK}" <<'PY'
import json, sys, yaml
work = sys.argv[1]
objects = [d for d in yaml.safe_load_all(open(f"{work}/parent.yaml")) if d]
keep = [d for d in objects
        if d["kind"] in ("Namespace", "AppProject", "Application")
        or (d["kind"] != "Job" and d["metadata"].get("namespace", "").startswith("adnr-"))]
# Kind skips the registration hook and has no OpenShift OAuth API.
[oauth] = [d for d in objects if d["kind"] == "Job" and d["metadata"]["name"].endswith("-oauth")]
[plan] = oauth["spec"]["template"]["spec"]["containers"][0]["env"]
for namespace, dashboards in json.loads(plan["value"]).items():
    for client in dashboards.values():
        keep.append({
            "apiVersion": "v1", "kind": "Secret",
            "metadata": {"namespace": namespace, "name": client["secretName"]},
            "stringData": {"client-secret": "kind-fixture"},
        })
yaml.safe_dump_all(keep, open(f"{work}/argo.yaml", "w"))
print(sum(d["kind"] == "Application" for d in keep), "Applications")
PY
kubectl apply -f "${WORK}/argo.yaml"
EXPECT=$(( SEATS * 4 ))

log "Wait for Argo CD to resolve every Application"
for _ in $(seq 1 60); do
  done_count=$(kubectl -n "${NS}" get applications.argoproj.io -o json \
    | python3 -c 'import json,sys; print(sum(1 for a in json.load(sys.stdin)["items"] if a.get("status",{}).get("sync",{}).get("revision") or a.get("status",{}).get("conditions")))')
  [[ "${done_count}" -ge "${EXPECT}" ]] && break
  sleep 5
done
kubectl -n "${NS}" get applications.argoproj.io

log "Assert Argo CD compared every Application cleanly"
# Argo CD records transient errors while the repo server and git server settle, so retry
# for two minutes; persistent conditions such as RepeatedResourceWarning still fail.
compared=0
for attempt in $(seq 1 24); do
  if kubectl -n "${NS}" get applications.argoproj.io -o json | python3 "${TESTS}/kind/check_argo_apps.py" "${EXPECT}" 2>"${WORK}/check.err"; then
    compared=1
    break
  fi
  sleep 5
done
if [[ "${compared}" != 1 ]]; then cat "${WORK}/check.err"; exit 1; fi

log "Run the offline object contract on what Argo CD applied"
for attempt in $(seq 1 24); do
  kubectl get deploy,sts,svc,job,cm,secret,sa,pvc -A -o yaml > "${WORK}/live.yaml"
  if python3 "${TESTS}/contract/check_objects.py" "${WORK}/live.yaml" 2>"${WORK}/objects.err"; then
    exit 0
  fi
  sleep 5
done
cat "${WORK}/objects.err"
exit 1
