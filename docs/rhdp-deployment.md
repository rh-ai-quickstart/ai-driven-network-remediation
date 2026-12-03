# Deploy on the Red Hat Demo Platform

This repository can be ordered through the **OpenShift Field Sourced Content (FSC)** catalog item. FSC deploys the Shared workshop chart from [`deploy/rhdp/`](../deploy/rhdp/) and can also deploy a Showroom lab guide from the repository root ([field-sourced-content-template PR #5](https://github.com/rhpds/field-sourced-content-template/pull/5)).

> **Status:** Shared FSC packaging matches the upstream Showroom pilot (per-seat Argo Applications, real AAP, LiteMaaS). Live RHDP order verification is still in progress. See [Verification](#verification).

## Order

| Setting | Value |
| --- | --- |
| Catalog item | **OpenShift Shared Clusters** (CNV), numbered learners (`user1`…) |
| Git repository URL | This repository (or your fork) |
| Revision | Branch or tag that contains `deploy/rhdp` |
| Path | `deploy/rhdp` |
| OpenShift AI base | **Required** (KServe predictors + enable-ai Job) |
| Ansible Automation Platform base | **Required** (real controller jobs + Lightspeed) |
| MaaS | LiteMaaS enabled, model `llama-scout-17b` |
| Deploy Showroom? | Yes if the revision includes `site.yml` / `content/` |

Each seat gets hub/edge namespaces `adnr-<guid>-<user>` and `…-edge`, Network + RAN dashboards (OpenShift login), real AAP org/templates, Gitea playbooks, CPU demo, and seat-scoped Llama Stack (no Llama Stack operator). ServiceNow stays mocked.

App images default to `quay.io/rh-ai-quickstart:0.1.5`. Child Applications deploy `hub/helm`, `edge/helm`, the CPU chart, and the pinned `mcp-servers` chart from the **same ordered revision** unless `quickstart.repoURL`/`revision` overrides them.

## How it works

```mermaid
flowchart TD
  order[Shared_FSC_order] --> parent[deploy_rhdp_parent]
  parent --> enableAi[enable_ai_Job]
  parent --> ns[seat_namespaces_RBAC]
  parent --> aap[AAP_bootstrap_Lightspeed]
  parent --> apps[Argo_child_Apps]
  apps --> hub[hub_helm_plus_llama_stack]
  apps --> edge[edge_helm]
  apps --> mcp[mcp_servers_chart]
  apps --> cpu[cpu_demo_chart]
  aap --> provision[AAP_provision_playbooks]
```

1. Validate Shared inputs (`multi_user`, `guid`, `bases.rhoai`, `bases.aap`, LiteMaaS, `aap.url`).
2. Enable KServe on `default-dsc` (`enable-ai` Job).
3. Create seat namespaces, AppProjects, network policies, predictors, model Secret.
4. AAP bootstrap (wave 0) then child Applications (wave 1) then AAP provision (wave 2).

Dashboard OAuth SubjectAccessReviews use `resourceName` scoped to the seat hub namespace. Gitea init preserves an existing seat token and GitOps Secret metadata across re-syncs.

## Offline checks

```bash
make rhdp-showroom-e2e
# equivalent to: make rhdp-contract-tests && make showroom-build
```

`rhdp-contract-tests` also runs `deploy/test-showroom.py` so seat namespaces, `ui-config.yml` tabs, and nav/images stay aligned with Shared FSC.

## Verification

### CI

- Unit Tests: `make rhdp-contract-tests` + `make showroom-build`
- RHDP E2E Tests: `make rhdp-showroom-e2e` (contracts + Antora)

These cover Shared parent/child renders, AAP/enable-ai/playbook unit tests, Showroom↔seat URL contracts, and a full Antora site build. Live OpenShift App-of-apps remains out of Kind scope.

### Live Shared order

- [ ] Order accepts repo/path with OpenShift AI + AAP + LiteMaaS
- [ ] `enable-ai`, bootstrap, child Apps, and provision succeed; second sync is clean
- [ ] Seat dashboards require login; Network jobs show real controller IDs
- [ ] `adnr-aap-console` readable by the numbered learner
- [ ] RAN detect/classify and CPU demo exercises work as in the Showroom guide
