# Showroom lab guide for the Red Hat Demo Platform

The guide is in `site.yml`, `ui-config.yml`, and `content/` at the repository root, the layout described in [field-sourced-content-template PR #5](https://github.com/rhpds/field-sourced-content-template/pull/5). Check **Deploy Showroom?** when ordering.

It describes the Shared Field Sourced Content deployment in `deploy/rhdp/` (see `docs/rhdp-deployment.md`): per-seat namespaces `adnr-<guid>-<user>`, real AAP and Lightspeed, mocked ServiceNow, Network and RAN workflows, and the CPU demo.

> **Status:** content matches upstream Showroom `main` (Shared seat guide). PR CI runs `make rhdp-showroom-e2e` (FSC contracts + Antora build). Still verify a live RHDP order before an event.

## Build

Run from the repository root before pushing (CI uses the same target):

```bash
make showroom-build
```

Or with the platform Antora image:

```bash
podman run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/antora:z" -w /antora --entrypoint antora quay.io/rhpds/antora:v1.3.0 site.yml
```

`docker run` works too. Output goes to `www/`. AsciiDoc and `antora.yml` errors do not fail an order, so check the build output and the `antora-builder` container logs. A clone error or a missing `site.yml` or `content/` gives a warning in the order details.

Guide↔Shared FSC URL contracts live in `deploy/test-showroom.py` (invoked from `make rhdp-contract-tests`).

## When changing the guide or deployment

- Seat namespaces come from `content/modules/ROOT/partials/seat-namespaces.adoc` (`adnr-{guid}-{user}` / `-edge`). Do not hardcode `hub` / `dark-noc-edge` in Antora attributes.
- `ui-config.yml` exposes Dashboard, AAP, and OpenShift tabs using `${GUID}`, `${USER}`, and `${DOMAIN}`.
- Keep Network/RAN screenshots aligned with real AAP outcomes (including the Lightspeed CPU images).
- `content/modules/ROOT/images/incident-response.svg` is a copy of `docs/images/incident-response.svg`.
- With a small model, demo decisions can differ between runs.

## Open questions and checks

- [x] Offline: seat partial + `ui-config.yml` tabs match Shared `adnr-{guid}-{user}` naming (`make rhdp-contract-tests`).
- [x] Offline: Antora build publishes every nav page and required images (`make showroom-build`).
- [ ] Live: Showroom tabs resolve for a Shared order (`GUID` / `USER` / `DOMAIN` injected).
- [ ] Live: numbered learners can open their hub dashboards and read `adnr-aap-console`.
- [ ] Live: the guide renders in Showroom and its steps match the environment.
