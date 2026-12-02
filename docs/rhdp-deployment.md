# Deploy on the Red Hat Demo Platform

This repository can be ordered through the **OpenShift Field Sourced Content (FSC)** catalog item. FSC deploys the application from `deploy/rhdp/`. It can also deploy a Showroom lab guide from the repository root, as described in [field-sourced-content-template PR #5](https://github.com/rhpds/field-sourced-content-template/pull/5). The application does not depend on a guide.

> **Status:** an earlier revision, based on upstream `3f01a9a`, was verified on OpenShift 4.22.13 with an FSC-style Argo CD `Application` (Network only, mocks, a self-hosted model): install, second sync, and recovery from a forced kill during a **Helm upgrade**. Recovery from a kill during the **initial install** (`pending-install`) now uninstalls the partial release; that path has not been live-verified. **The current branch (real AAP + Lightspeed on `deploy/rhdp`) has not been verified on a cluster or through an RHDP order.** See [Verification](#verification). Demo decisions can vary between runs with a small model.

RHDP supports cluster provisioning and some core workloads. The automation in this repository is the maintainers' responsibility.

## Order

| Setting | Value |
| --- | --- |
| Catalog item | **Dedicated Clusters**. The chart rejects Shared (multi-user) clusters. |
| Git repository URL | A public repository containing these files |
| Revision | A tag or branch. A raw commit SHA works on GitHub; other Git hosts often require a ref name |
| Path | `deploy/rhdp` |
| Deploy Showroom? | Check only if the repository has a lab guide (`site.yml`, `ui-config.yml`, `content/`) |
| Prerequisites | A default storage class, LiteMaaS, and the **Ansible Automation Platform** base. OpenShift AI and the Llama Stack operator are **not** required. |

Llama Stack runs as a plain `Deployment` (`llama-stack.managedByOperator=false`), so the installer does not touch any `DataScienceCluster`. The model endpoint must serve `/v1/models`: the chart waits for it before starting Llama Stack. The chart's wait step puts the model token in the pod spec and skips certificate verification. The whole installer Job, including retries, is limited to 90 minutes.

## What gets deployed

| Part | Behavior |
| --- | --- |
| Network workflow | Deployed |
| RAN workflow | Only when both predictor URLs are set |
| AAP | **Real controller only.** Seat org, token, Lightspeed, Gitea playbooks and 14 Network/RAN job templates |
| ServiceNow | Always mocked. Tickets are held in memory |
| Lightspeed, CPU demo | Enabled |
| Fast-path healer, LokiStack, log forwarding | Disabled |
| Dashboards | OpenShift login required |
| S4 and external Kafka Routes | Disabled. Both services stay reachable inside the cluster |

Real AAP reuses the order's controller in namespace `aap` and `aap-admin-credentials`. Bootstrap and provision live under `deploy/rhdp/files/aap/`; playbooks under `deploy/rhdp/files/playbooks/` publish into Gitea as `rhdp/*.yml`. The installer runs `make deploy` for hub/edge (existing charts) and sets `network.aapCredential.enabled=false` so the quickstart's org-1 credential hook does not compete with seat provision. Set `aap.consoleUser` so that OpenShift user can `get` `adnr-aap-console`; otherwise use `oc` as cluster-admin.

## How it works

Argo CD renders a thin `deploy/rhdp` wrapper (installer Job + one `aap.yaml` for seat AAP). App workloads stay in `hub/helm` and `edge/helm` via `make deploy`. Sync waves:

1. Bootstrap (wave 0): seat org, controller token, Lightspeed assistant.
2. Installer (wave 2): downloads pinned `oc`/`helm`, clones the ordered revision, recovers interrupted Helm releases, waits for `adnr-aap-access`, runs `make deploy`.
3. Provision (wave 3): Gitea playbooks and the 14 job templates.
4. Publishes dashboard URLs and AAP console hints in a `demo.redhat.com/userinfo` ConfigMap.

Running the Makefile keeps one source of truth for deployment settings. The trade-offs:

- FSC reports the order as provisioned before installation finishes. Argo CD health covers the Jobs, not every application resource `make deploy` creates.
- The installer service account has `cluster-admin`. Use disposable, dedicated clusters only.
- Application images default to `quay.io/rh-ai-quickstart:0.1.5`. For events, keep `app.imageVersion` on a tag that is never overwritten.
- The cluster needs outbound access to GitHub, the OpenShift mirror, `get.helm.sh`, the chart repository, container registries, and Hugging Face.
- Deleting the Argo CD Application does not uninstall the application. Retire the whole environment. AAP identities with `Prune=false` can outlive a Showroom reinstall until the order is deprovisioned.

## Settings

FSC injects `deployer`, `gitops`, and, when the catalog item provisions a model key, `litemaas`. The chart maps `litemaas` to the `ADNR_LLM_*` settings and appends `/v1` to the URL if it is missing. `aap.url` must be the order's HTTPS AAP gateway.

Other values are in [`deploy/rhdp/values.yaml`](../deploy/rhdp/values.yaml):

| Value | Use |
| --- | --- |
| `llm.url`, `llm.id`, `llm.token` | Model access when `litemaas` is not provided. Never commit a token. |
| `ran.detectUrl`, `ran.classifyUrl` | Enable RAN. Set both. |
| `ran.detectToken`, `ran.classifyToken` | Optional predictor tokens |
| `aap.url` | Required HTTPS AAP gateway |
| `aap.consoleUser` | OpenShift user bound to read `adnr-aap-console`. Empty skips the RoleBinding |
| `app.kafkaStorageClass` | Kafka storage class. Empty uses the cluster default |
| `app.imageRegistry`, `app.imageVersion` | Application images (defaults match the Makefile) |

The FSC role accepts extra Helm values, but we have not confirmed that the order form exposes them. If it does not, defaults can only be changed by committing to the ordered branch, which is unsuitable for tokens.

## Open questions for `#forum-demo-field-sourced-content`

1. Which OpenShift version do orders get? The quickstart documents 4.21+. A direct install worked on OpenShift 4.22.13.
2. How is MaaS access enabled, and does the provided model support what the Network agent needs?
3. Can an order pass extra Helm values (needed for RAN and `aap.consoleUser`)?
4. Which Dedicated cluster size should we order? The quickstart documents 8+ vCPU and 32+ GB RAM for Network, with no combined RAN figure.
5. Do ordered clusters have a default storage class?
6. Is the AAP gateway URL always injected as `aap.url` on Dedicated + AAP base orders?

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Order warns that Argo CD cannot deploy the repository | The warning includes the chart's message: no model, Shared cluster, missing `aap.url`/`deployer.domain`, or only one RAN URL. Also check the URL, revision, and path |
| Dashboards never appear | `oc logs -n adnr-installer job/adnr-installer` |
| `No default storage class` | Mark a storage class as default, then sync again |
| Helm times out | Pod status and events in `hub`; a pending volume claim or insufficient capacity |
| Incidents have no diagnosis | `oc logs -n hub deployment/hub-agent-service`, and model access |
| AAP bootstrap stuck | `oc logs -n aap job/hub-aap-bootstrap`; confirm `aap-admin-credentials` and Lightspeed on the `aap` CR |
| AAP provision stuck | `oc logs -n hub job/hub-aap-provision`; confirm Gitea and `noc-gitea-secret` after `make deploy` |
| Learner cannot read AAP console Secret | Set `aap.consoleUser` to their OpenShift username, or `oc get secret adnr-aap-console -n hub` as admin |

## Verification

### CI gates

**Offline contract** — `make rhdp-contract-tests` (workflow **RHDP contract tests**) on every PR:

- `helm lint -f deploy/rhdp/ci/lint-values.yaml` / `helm template` for Dedicated FSC values
- Reject Shared orders, missing `aap.url`, incomplete RAN, missing model
- Assert bootstrap → installer → provision sync waves and seat AAP objects
- Dry-run `make helm-install` with RHDP `HELM_EXTRA_ARGS` and assert the emitted overrides
- Assert `install.sh` keeps `make deploy`, `ENABLE_AAP_MOCK=false`, Lightspeed, and `network.aapCredential.enabled=false`
- AAP bootstrap/provision unit tests (`deploy/test-aap.py`) and ShellCheck on `install.sh`

**Kind / DinD e2e** — workflow **RHDP E2E Tests** (same cadence as Network/Telco):

- Same Kind/DinD path as Network e2e (`.github/actions/kind`) with `deploy_profile=rhdp`
- `scripts/ci/rhdp-kind-smoke.sh` runs `make helm-install` with the FSC installer Helm overrides, then asserts `deployment/llamastack-service`, no `aap-credential` Job, and hub/edge readiness
- Then runs `make network-integration-tests` (MCP, agent, chatbot, Llama Stack toolgroups, vector store) against that RHDP-shaped cluster
- Kind substitute: AAP mock + Lightspeed off (no controller / OpenShift Routes on Kind)

Network/Telco Kind e2e still cover the default (operator Llama Stack) path. Neither Kind job talks to a real AAP controller; live Showroom validation stays manual.

### Live RHDP order (manual / release)

Record the revision and results for each live order:

- [ ] The order accepts the repository and path (AAP base + LiteMaaS), and the `field-content` Application syncs.
- [ ] `hub-aap-bootstrap`, `adnr-installer`, and `hub-aap-provision` complete; a second sync also succeeds.
- [ ] Dashboard URLs appear in the order details.
- [ ] The Network dashboard requires login and loads.
- [ ] CrashLoop, OOM, and escalation incidents show real controller job IDs; templates use `rhdp/*.yml`.
- [ ] `adnr-aap-console` is readable via `aap.consoleUser` or admin `oc`.
- [ ] If RAN is enabled: antenna failure, congestion, and normal-traffic exercises behave as the guide describes.
