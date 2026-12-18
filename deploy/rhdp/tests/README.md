# RHDP tests

Everything that protects the Shared RHDP FSC chart (`deploy/rhdp`) lives here, and
nowhere else. `.helmignore` keeps this directory out of the rendered chart.

```
tests/
  run.py        runs every offline suite, prints one summary, exits non-zero on any failure
  contract/     renders the parent + hub/edge/mcp/cpu charts and checks the objects
    verify_rhdp.py   the big scenario: 1..40 seats, prefixes, hooks, RBAC, kubeconform
    invariants.py    cluster-free object checks (shared with the Kind tier)
    check_objects.py the same checks on a `kubectl get -o yaml` dump
  unit/         one file per piece of product code
    test_aap.py        AAP provisioner (deploy/rhdp/files/aap)
    test_dashboard_oauth.py  Dashboard OAuth clients and credential retries
    test_enable_ai.py  OpenShift AI enablement hook
    test_playbooks.py  Ansible playbooks (needs ansible-playbook; uv provides it)
    test_showroom.py   Showroom guide contract (content/, site.yml, ui-config.yml)
    test_invariants.py invariants red/green + guard against fork URLs and fork-only branches
  kind/         tier 2: a real Argo CD on Kind
    rhdp-kind-argo.sh  driver (docker, kind, kubectl, helm, network)
    check_argo_apps.py fails on RepeatedResourceWarning, ComparisonError, ...
    stub_crds.py       stub CRDs for OpenShift / AAP / OpenShift AI kinds
```

## Run

| What | Command | Needs |
|---|---|---|
| Offline suites (CI: "RHDP contract tests") | `make rhdp-contract-tests` | helm, uv or python3 with PyYAML; `kubeconform` is used when installed (`RHDP_REQUIRE_KUBECONFORM=1` makes it mandatory) |
| Argo CD on Kind (CI: "RHDP Argo CD on Kind") | `make rhdp-kind-argo` | docker, kind, kubectl, helm, network (`KEEP_CLUSTER=0` deletes the cluster; `SEATS=2`) |
| Showroom guide build (CI: "Showroom Antora build") | `make showroom-build` | npm |

The order fixture is `deploy/rhdp/pilot.example.yaml`. Tests read it and never edit it.

## Where each fixed bug is locked in

| Bug | Check |
|---|---|
| #242 seats generated from `user.count` | `contract/verify_rhdp.py`: 1, 2, prefixed and 1–40 seat renders |
| #242 AAP provision must run PostSync | `verify_rhdp.py::check_aap_order`, `invariants.hook_needs` |
| #243 custom seat prefixes | `verify_rhdp.py`: `learner`, `"2"`, explicit `user1`, matrix rejections |
| #244 duplicate `llamastack-service` | `verify_rhdp.py::check_seat` (single source, no duplicates), `invariants.unique_resources`, Argo CD on Kind (`RepeatedResourceWarning`) |
| #244 apiToken `bad substitution` | `verify_rhdp.py::check_model_probe` runs the real `wait-for-models` script |
| Multi-seat MaaS key reuse | `verify_rhdp.py`: one `adnr-maas` Secret per seat |
| Seat-scoped AAP execution environment | `unit/test_aap.py` |
| Dashboard OAuth registration per seat | `unit/test_dashboard_oauth.py`, `verify_rhdp.py::check_dashboard_oauth` |
| Pinned dashboard Route hostnames | `verify_rhdp.py` accepts a 63-character RAN label and rejects 64 during the parent chart render |
| Fixtures pointing at a personal fork | `unit/test_invariants.py::NoForkReferences` |

A new `fix(rhdp)` should add or extend a check here and a row in this table.

## Network dependencies

The suites pull the `mcp-servers` chart and the hub chart dependencies from
`ai-architecture-charts`, `kubeconform` fetches schemas from GitHub, and the Kind tier
pulls images from quay.io and Alpine mirrors. An outage there fails the run even when
the change is fine.

## What this cannot cover

Real OpenShift behavior (SCCs, Routes, OAuth), the real AAP and LiteMaaS APIs, hook
execution order at runtime, and Argo CD controller sizing at scale need a real cluster.
