# Showroom lab guide for the Red Hat Demo Platform

The guide is in `site.yml`, `ui-config.yml`, and `content/` at the repository root, the layout described in [field-sourced-content-template PR #5](https://github.com/rhpds/field-sourced-content-template/pull/5). Check **Deploy Showroom?** when ordering.

It describes the Field Sourced Content deployment in `deploy/rhdp/` (see `docs/rhdp-deployment.md`): Network with mock AAP and ServiceNow, no Lightspeed or CPU demo, and optional RAN.

> **Status:** the guide builds with Antora. **It has not been verified in Showroom or on an RHDP order.**

## Build

Run from the repository root before pushing:

```bash
podman run --rm -v "$PWD:/antora:z" -w /antora --entrypoint antora quay.io/rhpds/antora:v1.3.0 site.yml
```

`docker run` works too. Output goes to `www/`. AsciiDoc and `antora.yml` errors do not fail an order, so check the build output and the `antora-builder` container logs. A clone error or a missing `site.yml` or `content/` gives a warning in the order details.

## When changing the guide or deployment

- The namespace names in `content/antora.yml` must match `app` in `deploy/rhdp/values.yaml`.
- The guide describes mocked automation. Update it if you enable real AAP or Lightspeed.
- Network dashboard screenshots come from other environments, some with real AAP.
- `content/modules/ROOT/images/incident-response.svg` is a copy of `docs/images/incident-response.svg`.
- With a small model, demo decisions can differ between runs.

## Open questions and checks

- [ ] A content-only `ui-config.yml` with an empty `tabs` list renders correctly.
- [ ] Confirm which user data reaches the guide. It does not depend on any, because namespaces are fixed. It shows direct links when `openshift_console_url`, `network_dashboard_url`, or `ran_dashboard_url` are available.
- [ ] The guide renders in Showroom, including diagrams and images, and its steps match the environment.
