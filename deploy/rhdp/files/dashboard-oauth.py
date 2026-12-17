"""Register the order's dashboard OAuth clients and provision their credentials."""

import json
import os
import secrets
import ssl
from base64 import b64encode
from pathlib import Path

from api import API, StatusError


OAUTH_CLIENTS = "/apis/oauth.openshift.io/v1/oauthclients"
NAMESPACES = "/api/v1/namespaces"
SCOPES = ["user:info", "user:check-access"]


def create_or_read(api, path, body):
    try:
        return api.request("POST", path, body)
    except StatusError as exc:
        if exc.status != 409:
            raise
    return api.request("GET", f"{path}/{body['metadata']['name']}")


def provision_dashboard(api, namespace, owner, dashboard):
    client_id = dashboard["id"]
    options = {
        "grantMethod": "auto",
        "redirectURIs": [f"https://{dashboard['host']}/oauth/callback"],
        "scopeRestrictions": [{"literals": SCOPES}],
    }
    client = create_or_read(api, OAUTH_CLIENTS, {
        "apiVersion": "oauth.openshift.io/v1",
        "kind": "OAuthClient",
        "metadata": {"name": client_id, "ownerReferences": [owner]},
        "secret": secrets.token_urlsafe(32),
        **options,
    })
    if (client["metadata"].get("ownerReferences") != [owner]
            or any(client.get(key) != value for key, value in options.items())
            or client.get("additionalSecrets")
            or not client.get("secret")):
        raise RuntimeError(f"Existing OAuth client {client_id} does not match the dashboard registration")

    # The client is the source of its credential, including on retries after a partial run.
    secret_name = dashboard["secretName"]
    data = {"client-secret": b64encode(client["secret"].encode()).decode()}
    credential = create_or_read(api, f"{NAMESPACES}/{namespace}/secrets", {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": secret_name, "ownerReferences": [owner]},
        "type": "Opaque",
        "immutable": True,
        "data": data,
    })
    if (credential["metadata"].get("ownerReferences") != [owner]
            or credential.get("data") != data or credential.get("immutable") is not True):
        raise RuntimeError(f"Existing dashboard credential {namespace}/{secret_name} does not match the OAuth client")
    print(f"Dashboard OAuth client ready: {client_id}", flush=True)


def provision(api, seats):
    for namespace, dashboards in seats.items():
        resource = api.request("GET", f"{NAMESPACES}/{namespace}")
        # Kubernetes removes the cluster-scoped clients when the seat namespace is deleted.
        owner = {"apiVersion": "v1", "kind": "Namespace", "name": namespace, "uid": resource["metadata"]["uid"]}
        for dashboard in dashboards.values():
            provision_dashboard(api, namespace, owner, dashboard)


if __name__ == "__main__":
    account = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    context = ssl.create_default_context(cafile=str(account / "ca.crt"))
    api = API("https://kubernetes.default.svc", (account / "token").read_text().strip(), context=context)
    provision(api, json.loads(os.environ["DASHBOARD_OAUTH_SEATS"]))
