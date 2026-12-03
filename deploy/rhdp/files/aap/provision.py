"""Install the job templates visible to one learner's runtime identity."""
from base64 import b64decode, b64encode
import json
import os
from pathlib import Path

from api import API, PREFIX, StatusError, wait_for

RAN_TEMPLATES = (
    "ran-cell-recovery",
    "ran-interference-mitigation",
    "ran-severe-interference-mitigation",
    "ran-rf-filter-response",
    "ran-doppler-shift-response",
    "ran-handover-stabilization",
    "ran-buffer-relief",
    "ran-resource-allocation-correction",
    "ran-load-balance",
    "ran-sudden-congestion-relief",
    "ran-generic-remediation",
)


def publish_playbooks(gitea, directory):
    # Generated playbooks use playbooks/*.yaml. Reserve fsc/ for trusted
    # chart content and compare bytes so a retry does not create a commit.
    for name in ("network.yml", "ran.yml"):
        content = (directory / name).read_bytes()
        path = f"/api/v1/repos/noc/generated-playbooks/contents/fsc/{name}"
        payload = {"content": b64encode(content).decode(), "message": f"Install FSC {name}"}
        try:
            current = gitea.request("GET", path)
        except StatusError as exc:
            if exc.status != 404:
                raise
            gitea.request("POST", path, payload)
        else:
            if b64decode(current["content"]) != content:
                gitea.request("PUT", path, {**payload, "sha": current["sha"]})


class Seat:
    def __init__(self, api, config):
        self.api = api
        self.config = config
        self.marker = "adnr-seat:" + config["tenant"]
        self.org = None

    def authorize(self):
        users = self.api.request("GET", PREFIX + "me/")["results"]
        if len(users) != 1 or users[0].get("is_superuser") or users[0].get("is_system_auditor"):
            raise RuntimeError("AAP_TOKEN must be a seat identity, not a system administrator/auditor")
        organizations = self.api.listing("organizations")
        if len(organizations) != 1 or organizations[0]["name"] != self.config["tenant"]:
            raise RuntimeError("AAP_TOKEN must see exactly the configured seat organization")
        self.org = organizations[0]["id"]

    def upsert(self, resource, name, fields):
        objects = self.api.listing(resource, name=name, organization=self.org)
        if len(objects) > 1:
            raise RuntimeError("Ambiguous managed AAP object")
        body = {"name": name, "description": self.marker, "organization": self.org, **fields}
        if objects:
            if objects[0].get("description") != self.marker:
                raise RuntimeError("Refusing to adopt an AAP object owned by another configuration")
            return self.api.request("PATCH", f"{PREFIX}{resource}/{objects[0]['id']}/", body)
        return self.api.request("POST", PREFIX + resource + "/", body)

    def sync_project(self, project):
        project_id = project["id"]

        # Initial project creation can already have started an update.
        def idle():
            current = self.api.request("GET", f"{PREFIX}projects/{project_id}/")
            return current if current.get("status") not in ("pending", "waiting", "running", "updating") else None

        wait_for(idle, "project to become idle")
        update = self.api.request("POST", f"{PREFIX}projects/{project_id}/update/", {})

        def finished():
            status = self.api.request("GET", f"{PREFIX}project_updates/{update['id']}/")["status"]
            if status in ("failed", "error", "canceled"):
                raise ValueError("AAP project synchronization failed")
            return status == "successful"

        wait_for(finished, "successful AAP project sync")

    def provision(self, target_token, target_ca, gitea_token, playbook_dir):
        self.authorize()
        # The Gitea init hook creates this public repository. Do not proceed
        # merely because the Gitea StatefulSet or controller pod is healthy.
        gitea = API(f"http://gitea.{self.config['tenant']}.svc:3000", gitea_token, scheme="token")
        wait_for(lambda: gitea.request("GET", "/api/v1/repos/noc/generated-playbooks"), "Gitea repository")
        publish_playbooks(gitea, playbook_dir)
        inventory = self.upsert("inventories", "inventory", {})
        hosts = self.api.listing("hosts", inventory=inventory["id"], name="localhost")
        if not hosts:
            self.api.request(
                "POST",
                f"{PREFIX}inventories/{inventory['id']}/hosts/",
                {
                    "name": "localhost",
                    "variables": json.dumps({"ansible_connection": "local"}),
                },
            )
        # EE names are cluster-global in AAP (not org-scoped). Seat-prefix them
        # so Shared multi-seat orders do not collide on POST.
        environment = self.upsert(
            "execution_environments",
            f"{self.config['tenant']}-execution",
            {
                "image": self.config["execution_environment_image"],
                "pull": "missing",
            },
        )
        kinds = self.api.listing("credential_types", kind="kubernetes", managed=True)
        if len(kinds) != 1:
            raise RuntimeError("Expected one built-in Kubernetes credential type")
        credential = self.upsert(
            "credentials",
            "target",
            {
                "credential_type": kinds[0]["id"],
                "inputs": {
                    "host": "https://kubernetes.default.svc",
                    "bearer_token": target_token,
                    "verify_ssl": True,
                    "ssl_ca_cert": target_ca,
                },
            },
        )
        generated = self.upsert(
            "projects",
            "lightspeed-generated",
            {
                "scm_type": "git",
                "scm_url": gitea.url + "noc/generated-playbooks.git",
                "scm_branch": "main",
                "scm_update_on_launch": False,
            },
        )
        self.sync_project(generated)
        playbooks = {
            "restart-nginx": "fsc/network.yml",
            "scale-up-workers": "fsc/network.yml",
            "lightspeed-runner": "fsc/network.yml",
            **{name: "fsc/ran.yml" for name in RAN_TEMPLATES},
        }
        variables = {
            "namespace": self.config["edge_namespace"],
            "edge_namespace": self.config["edge_namespace"],
            "lab_namespace": self.config["edge_namespace"],
            "lab_state_name": "adnr-ran-state",
            "deployment_name": "edge-nginx",
            "deployment": "edge-nginx",
        }
        for name, playbook in playbooks.items():
            template = self.upsert(
                "job_templates",
                name,
                {
                    "job_type": "run",
                    "project": generated["id"],
                    "playbook": playbook,
                    "inventory": inventory["id"],
                    "execution_environment": environment["id"],
                    "ask_variables_on_launch": True,
                    "extra_vars": json.dumps({**variables, "remediation_action": name}),
                },
            )
            attached = self.api.request("GET", f"{PREFIX}job_templates/{template['id']}/credentials/")["results"]
            if any(item["id"] != credential["id"] for item in attached):
                raise RuntimeError("Unexpected credentials attached to managed template")
            if not attached:
                self.api.request(
                    "POST", f"{PREFIX}job_templates/{template['id']}/credentials/", {"id": credential["id"]}
                )
        print("AAP project synchronized and 14 seat templates configured", flush=True)


if __name__ == "__main__":
    config = json.loads(os.environ["TENANT_CONFIG"])
    api = API(config["aap_url"], Path("/auth/aap/AAP_TOKEN").read_text().strip())
    Seat(api, config).provision(Path("/auth/target/token").read_text().strip(),
                                Path("/auth/target/ca.crt").read_text(),
                                wait_for(lambda: Path("/auth/gitea/GITEA_TOKEN").read_text().strip(), "seat Gitea token"),
                                Path(__file__).parent)
