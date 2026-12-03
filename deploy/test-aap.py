"""Exercise the catalog gateway and controller contracts without an order."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy/rhdp/files/aap"))
sys.dont_write_bytecode = True
import bootstrap
import provision


class Controller:
    def __init__(self):
        self.objects = {
            name: []
            for name in (
                "inventories",
                "hosts",
                "execution_environments",
                "credentials",
                "projects",
                "job_templates",
            )
        }
        self.objects["organizations"] = [{"id": 21, "name": "seat-alpha"}]
        self.objects["credential_types"] = [{"id": 17, "kind": "kubernetes", "managed": True}]
        self.credentials = {}
        self.user = {"id": 41, "is_superuser": False, "is_system_auditor": False}
        self.next_id = 100
        self.writes = []

    def listing(self, resource, **params):
        return [
            copy.deepcopy(obj)
            for obj in self.objects[resource]
            if all(obj.get(key) == value for key, value in params.items())
        ]

    def request(self, method, path, body=None):
        parts = path.removeprefix(provision.PREFIX).strip("/").split("/")
        resource = parts[0]
        if method == "GET" and resource == "me":
            return {"results": [self.user]}
        if resource == "project_updates":
            return {"status": "successful"}
        if method != "GET":
            self.writes.append((method, path, copy.deepcopy(body)))
        if len(parts) == 3 and parts[2] == "credentials":
            attached = self.credentials.setdefault(int(parts[1]), [])
            if method == "POST":
                attached.append({"id": body["id"]})
            return {"results": attached}
        if len(parts) == 3 and parts[2] == "update":
            return {"id": 1000}
        if len(parts) == 3 and parts[2] == "hosts":
            resource = "hosts"
            body = {**body, "inventory": int(parts[1])}
            parts = [resource]
        if method == "POST":
            self.next_id += 1
            obj = {"id": self.next_id, **body}
            if resource == "projects":
                obj["status"] = "successful"
            self.objects[resource].append(obj)
            return copy.deepcopy(obj)
        obj = next(x for x in self.objects[resource] if x["id"] == int(parts[1]))
        if method == "PATCH":
            obj.update(body)
        if method == "DELETE":
            self.objects[resource].remove(obj)
        return copy.deepcopy(obj)


class Gitea:
    url = "http://gitea.seat-alpha.svc:3000/"

    def request(self, method, path, body=None):
        if "/contents/" in path and method == "GET":
            raise provision.StatusError(method, path, 404)
        return {"name": "generated-playbooks"}


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.api = Controller()
        self.config = {
            "tenant": "seat-alpha",
            "edge_namespace": "seat-alpha-edge",
            "execution_environment_image": "example.invalid/ee@sha256:" + "b" * 64,
        }
        self.seat = provision.Seat(self.api, self.config)

    def provision(self):
        with patch.object(provision, "API", return_value=Gitea()):
            self.seat.provision("TARGET_TOKEN_SENTINEL", "TARGET_CA_SENTINEL", "GITEA_SENTINEL",
                                ROOT / "deploy/rhdp/files/playbooks")

    def test_execution_environment_name_is_seat_scoped(self):
        self.provision()
        self.assertEqual(
            [obj["name"] for obj in self.api.objects["execution_environments"]],
            ["seat-alpha-execution"],
        )

    def test_retry_reuses_the_same_fourteen_templates_and_credentials(self):
        self.provision()
        ids = {name: [obj["id"] for obj in objects] for name, objects in self.api.objects.items()}
        self.provision()
        self.assertEqual(ids, {name: [obj["id"] for obj in objects] for name, objects in self.api.objects.items()})
        templates = self.api.objects["job_templates"]
        self.assertEqual(len(templates), 14)
        self.assertEqual(
            {obj["name"] for obj in templates},
            {
                name
                for name in (*provision.RAN_TEMPLATES, "lightspeed-runner", "restart-nginx", "scale-up-workers")
            },
        )
        for obj in templates:
            self.assertTrue(obj["ask_variables_on_launch"])
            self.assertEqual(len(self.api.credentials[obj["id"]]), 1)
            self.assertEqual(obj["organization"], 21)
        target = self.api.objects["credentials"][0]["inputs"]
        self.assertTrue(target["verify_ssl"])
        self.assertEqual(target["ssl_ca_cert"], "TARGET_CA_SENTINEL")
        for obj in templates:
            self.assertTrue((ROOT / "deploy/rhdp/files/playbooks" / Path(obj["playbook"]).name).is_file())
            self.assertEqual(json.loads(obj["extra_vars"])["remediation_action"], obj["name"])

    def test_shared_admin_and_multi_org_tokens_fail_before_mutation(self):
        for flag in ("is_superuser", "is_system_auditor"):
            self.api.user[flag] = True
            with self.assertRaisesRegex(RuntimeError, "seat identity"):
                self.seat.authorize()
            self.api.user[flag] = False
        self.api.objects["organizations"].append({"id": 22, "name": "another-seat"})
        with self.assertRaisesRegex(RuntimeError, "exactly"):
            self.seat.authorize()
        self.assertFalse(self.api.writes)

    def test_never_adopts_existing_foreign_configuration(self):
        self.api.objects["inventories"].append(
            {"id": 32, "name": "inventory", "organization": 21, "description": "someone else"}
        )
        with self.assertRaisesRegex(RuntimeError, "Refusing to adopt"):
            self.provision()
        self.assertFalse(self.api.writes)

    def test_project_failure_fails_the_provisioning_job(self):
        original = self.api.request

        def request(method, path, body=None):
            if "project_updates/" in path:
                return {"status": "failed"}
            return original(method, path, body)

        self.api.request = request
        with self.assertRaisesRegex(ValueError, "synchronization failed"):
            self.provision()
        self.assertFalse(self.api.objects["job_templates"])

    def test_pagination_and_cross_origin_protection(self):
        api = provision.API("https://aap.example.invalid", "TOKEN_SENTINEL")
        with patch.object(
            api,
            "request",
            side_effect=[
                {"results": [{"id": 1}], "next": "https://aap.example.invalid/api/controller/v2/projects/?page=2"},
                {"results": [{"id": 2}], "next": None},
            ],
        ):
            self.assertEqual(api.listing("projects"), [{"id": 1}, {"id": 2}])
        with self.assertRaisesRegex(RuntimeError, "different origin"):
            api.request("GET", "https://another.example.invalid/steal")


class PlaybookProjectTests(unittest.TestCase):
    def test_sync_only_commits_changed_playbooks(self):
        directory = ROOT / "deploy/rhdp/files/playbooks"
        unchanged = provision.b64encode((directory / "network.yml").read_bytes()).decode()
        gitea = Mock()
        gitea.request.side_effect = [{"content": unchanged}, {"content": "", "sha": "before"}, {}]
        provision.publish_playbooks(gitea, directory)
        calls = [call.args for call in gitea.request.call_args_list]
        self.assertEqual([call[0] for call in calls], ["GET", "GET", "PUT"])
        self.assertEqual(calls[-1][2]["sha"], "before")
        self.assertEqual(provision.b64decode(calls[-1][2]["content"]), (directory / "ran.yml").read_bytes())


class GatewayTests(unittest.TestCase):
    def test_only_grant_the_expected_seat_role(self):
        admin = Mock()
        admin.listing.side_effect = [[], [{"id": 3}], []]
        admin.request.side_effect = [{"id": 2}, {}]
        with patch.object(bootstrap, "API") as identity:
            identity.return_value.request.return_value = {"results": [{"id": 2, "is_superuser": False}]}
            bootstrap.seat_identity(admin, "https://aap.invalid", "seat-a", "fake-password", 1, "Organization Admin")
        admin.request.assert_called_with("POST", bootstrap.GATEWAY + "role_user_assignments/",
                                         {"object_id": 1, "role_definition": 3, "user": 2})

    def test_never_adopt_another_org(self):
        admin = Mock()
        admin.listing.return_value = [{"id": 1, "description": "an unrelated organization"}]
        with self.assertRaisesRegex(RuntimeError, "different owner"):
            bootstrap.seat_org(admin, "seat-a")
        admin.request.assert_not_called()

    def test_never_publish_viewer_credential_with_cross_seat_scope(self):
        viewer = Mock()
        viewer.request.return_value = {"results": [{"id": 5, "username": "seat-a-viewer", "is_superuser": False,
                                                    "is_system_auditor": False}]}
        viewer.listing.return_value = [{"name": "seat-a", "id": 1}, {"name": "seat-b", "id": 2}]
        with self.assertRaisesRegex(ValueError, "assigned organization"):
            bootstrap.controller_scope(viewer, "seat-a-viewer", "seat-a")
        viewer.listing.assert_called_once_with("organizations")

    def test_only_release_token_after_expected_controller_scope_appears(self):
        with patch.object(bootstrap, "API") as client:
            api = client.return_value
            api.request.return_value = {"results": [{"username": "seat-a", "id": 2, "is_superuser": False,
                                                     "is_system_auditor": False}]}
            api.listing.side_effect = [[], [{"name": "seat-a", "id": 21}], [{"name": "seat-b", "id": 22}]]
            check = lambda: bootstrap.verify_token("https://aap.invalid", "test-token", "seat-a")
            self.assertFalse(check())
            self.assertTrue(check())
            with self.assertRaisesRegex(ValueError, "assigned organization"):
                check()


if __name__ == "__main__":
    unittest.main()
