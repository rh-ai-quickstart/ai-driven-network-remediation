# Showroom lab guide for the Red Hat Demo Platform

The guide is in `site.yml`, `ui-config.yml`, and `content/` at the repository root, the layout described in [field-sourced-content-template PR #5](https://github.com/rhpds/field-sourced-content-template/pull/5). Check **Deploy Showroom?** when ordering.

It describes the Shared Field Sourced Content deployment in `deploy/rhdp/` (see `docs/rhdp-deployment.md`): per-seat namespaces `adnr-<guid>-<user>`, real AAP and Lightspeed, mocked ServiceNow, Network and RAN workflows, and the CPU demo.

> **Status:** content matches upstream Showroom `main` (Shared seat guide). Verify the build and a live RHDP order before an event.

## Build

Run from the repository root before pushing:

```bash
podman run --rm -v "$PWD:/antora:z" -w /antora --entrypoint antora quay.io/rhpds/antora:v1.3.0 site.yml
```

`docker run` works too. Output goes to `www/`. AsciiDoc and `antora.yml` errors do not fail an order, so check the build output and the `antora-builder` container logs. A clone error or a missing `site.yml` or `content/` gives a warning in the order details.

## When changing the guide or deployment

- Seat namespaces come from `content/modules/ROOT/partials/seat-namespaces.adoc` (`adnr-{guid}-{user}` / `-edge`). Do not hardcode `hub` / `dark-noc-edge` in Antora attributes.
- `ui-config.yml` exposes Dashboard, AAP, and OpenShift tabs using `${GUID}`, `${USER}`, and `${DOMAIN}`.
- Keep Network/RAN screenshots aligned with real AAP outcomes (including the Lightspeed CPU images).
- `content/modules/ROOT/images/incident-response.svg` is a copy of `docs/images/incident-response.svg`.
- With a small model, demo decisions can differ between runs.

## Open questions and checks

- [ ] Showroom tabs resolve for a Shared order (`GUID` / `USER` / `DOMAIN` injected).
- [ ] Numbered learners can open their hub dashboards and read `adnr-aap-console`.
- [ ] The guide renders in Showroom, including diagrams and images, and its steps match the environment.
