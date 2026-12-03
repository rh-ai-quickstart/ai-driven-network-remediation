"""Enable the catalog assistant and issue one organization-scoped controller token."""
import hashlib
import os
import secrets
import ssl
from base64 import b64decode
from pathlib import Path

from api import API, PREFIX, StatusError, wait_for

GATEWAY = "/api/gateway/v1/"
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
MERGE = "application/merge-patch+json"


def field(secret, key):
    return b64decode(secret.get("data", {}).get(key, "")).decode()


def find(api, resource, prefix=GATEWAY, **filters):
    rows = api.listing(resource, prefix=prefix, **filters)
    if len(rows) > 1:
        raise RuntimeError(f"Ambiguous AAP {resource}")
    return rows[0] if rows else None


def seat_org(admin, seat):
    marker = "adnr-seat:" + seat
    org = find(admin, "organizations", name=seat)
    if not org:
        org = admin.request("POST", GATEWAY + "organizations/", {"name": seat, "description": marker})
    if org["description"] != marker:
        raise RuntimeError("AAP organization already exists with a different owner")
    return org["id"]


def grant_role(admin, prefix, name, org, user):
    role = find(admin, "role_definitions", prefix, name=name)
    if not role:
        raise RuntimeError(f"Missing AAP role {name}")
    grant = {"role_definition": role["id"], "user": user, "object_id": org}
    if not find(admin, "role_user_assignments", prefix, **grant):
        admin.request("POST", prefix + "role_user_assignments/", grant)


def seat_identity(admin, url, username, password, org, role):
    user = find(admin, "users", username=username)
    if not user:
        user = admin.request("POST", GATEWAY + "users/", {
            "username": username, "password": password, "email": f"{username}@example.invalid",
        })
    # Authenticate before granting any role to an existing account.
    identity = API(url, basic=f"{username}:{password}")
    me, = identity.request("GET", GATEWAY + "me/")["results"]
    if me["id"] != user["id"] or me["is_superuser"] or me.get("is_platform_auditor"):
        raise RuntimeError("Expected a dedicated, non-administrator platform identity")
    grant_role(admin, GATEWAY, role, org, user["id"])
    return identity


def controller_scope(api, username, organization):
    users = api.request("GET", PREFIX + "me/")["results"]
    orgs = api.listing("organizations")
    if not users or not orgs:
        return None
    if (len(users) != 1 or users[0]["username"] != username or users[0]["is_superuser"] or
            users[0]["is_system_auditor"] or [org["name"] for org in orgs] != [organization]):
        raise ValueError("Controller identity must have access to exactly the assigned organization")
    return orgs[0]["id"], users[0]["id"]


def verify_token(url, token, seat):
    return controller_scope(API(url, token), seat, seat)


def main():
    seat = os.environ["SEAT"]
    kube = API("https://kubernetes.default.svc", (SA / "token").read_text().strip(),
               ssl.create_default_context(cafile=str(SA / "ca.crt")))
    aap = "/api/v1/namespaces/aap/secrets/"
    if os.environ["ENABLE_ASSISTANT"] == "true":
        kube.request("PATCH", "/apis/aap.ansible.com/v1alpha1/namespaces/aap/ansibleautomationplatforms/aap",
                     {"spec": {"lightspeed": {"disabled": False, "chatbot_config_secret_name": os.environ["MODEL_SECRET"]}}}, MERGE)
    url = Path("/admin/url").read_text().strip().rstrip("/")
    if not url.startswith("https://") or url != os.environ["AAP_URL"].rstrip("/"):
        raise ValueError("Catalog gateway URL differs from the CNV administrator Secret")
    admin = API(url, basic=Path("/admin/username").read_text() + ":" + Path("/admin/password").read_text())
    private = aap + seat + "-identity"
    state = kube.request("GET", private)
    passwords = {key: field(state, key) or secrets.token_urlsafe(32) for key in ("password", "viewer-password")}
    if any(not field(state, key) for key in passwords):
        kube.request("PATCH", private, {"metadata": {"resourceVersion": state["metadata"]["resourceVersion"]},
                                        "stringData": passwords}, MERGE)
    org = seat_org(admin, seat)
    identity = seat_identity(admin, url, seat, passwords["password"], org, "Organization Admin")
    viewer = seat + "-viewer"
    viewer_api = seat_identity(admin, url, viewer, passwords["viewer-password"], org, "Organization Member")

    # Gateway and controller primary keys can differ. Resolve both objects
    # inside the controller before granting its read-only organization role.
    controller_org, controller_user = wait_for(lambda: controller_scope(viewer_api, viewer, seat),
                                               "controller viewer membership")
    grant_role(admin, PREFIX, "Organization Audit", controller_org, controller_user)
    kube.request("PATCH", f"/api/v1/namespaces/{seat}/secrets/adnr-aap-console",
                 {"stringData": {"url": url, "username": viewer, "password": passwords["viewer-password"]}}, MERGE)
    token = field(state, "token")
    if token:
        try:
            verify_token(url, token, seat)
        except StatusError as exc:
            if exc.status != 401:
                raise
            token = ""
    if not token:
        token = identity.request("POST", GATEWAY + "tokens/", {
            "scope": "write", "description": "Network Remediation FSC", "application": None,
        })["token"]
        kube.request("PATCH", private, {"stringData": {"token": token}}, MERGE)
    wait_for(lambda: verify_token(url, token, seat), "controller identity replication")
    key = wait_for(lambda: field(kube.request("GET", aap + "aap-lightspeed-chatbot-api-key"), "api_key"),
                   "operator-generated Lightspeed API key", timeout=1500)
    kube.request("PATCH", f"/api/v1/namespaces/{seat}/secrets/adnr-aap-access",
                 {"stringData": {"AAP_TOKEN": token, "api_key": key}}, MERGE)
    # These consumers read Secret keys at process start. Restore interrupted
    # rotations on retry by reconciling the pod annotation every time.
    for workload, credential in (("hub-agent-service", key), ("hub-ran-remediation-service", token),
                                 ("mcp-noc-aap", token)):
        digest = hashlib.sha256(credential.encode()).hexdigest()
        try:
            kube.request("PATCH", f"/apis/apps/v1/namespaces/{seat}/deployments/{workload}",
                         {"spec": {"template": {"metadata": {"annotations": {"adnr.io/aap-credential": digest}}}}}, MERGE)
        except StatusError as exc:
            if exc.status != 404:
                raise
    print(f"Controller and Ansible Lightspeed credentials ready for {seat}", flush=True)


if __name__ == "__main__":
    main()
