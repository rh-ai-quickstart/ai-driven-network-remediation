"""Exercise dashboard registration and credential recovery without a cluster."""

import copy
import runpy
import sys
import unittest
from base64 import b64decode
from pathlib import Path

FILES = Path(__file__).resolve().parents[2] / "files"
sys.path.insert(0, str(FILES / "aap"))
sys.dont_write_bytecode = True
from api import StatusError

OAUTH = runpy.run_path(str(FILES / "dashboard-oauth.py"))
CLIENTS = "/apis/oauth.openshift.io/v1/oauthclients"
NAMESPACES = "/api/v1/namespaces"
SEATS = {
    seat: {
        component: {
            "id": f"hub-{component}-{seat}",
            "host": f"hub-{component}-{seat}.apps.example.invalid",
            "secretName": f"hub-{component}-oauth-client",
        }
        for component in ("frontend", "ran-frontend")
    }
    for seat in ("adnr-demo-user1", "adnr-demo-user2")
}


class Kubernetes:
    def __init__(self):
        self.objects = {
            f"{NAMESPACES}/{seat}": {"metadata": {"uid": f"{seat}-uid"}}
            for seat in SEATS
        }
        self.unavailable = None

    def request(self, method, path, body=None):
        if method == "GET":
            return copy.deepcopy(self.objects[path])
        assert method == "POST", method
        if path == self.unavailable:
            raise StatusError(method, path, 503)
        resource = f"{path}/{body['metadata']['name']}"
        if resource in self.objects:
            raise StatusError(method, resource, 409)
        self.objects[resource] = copy.deepcopy(body)
        return copy.deepcopy(body)


class DashboardOAuthTests(unittest.TestCase):
    def test_clients_and_credentials_are_unique_per_dashboard_and_seat(self):
        api = Kubernetes()
        OAUTH["provision"](api, SEATS)
        credentials = set()
        for seat, dashboards in SEATS.items():
            for dashboard in dashboards.values():
                client = api.objects[f"{CLIENTS}/{dashboard['id']}"]
                secret = api.objects[f"{NAMESPACES}/{seat}/secrets/{dashboard['secretName']}"]
                self.assertEqual(client["grantMethod"], "auto")
                self.assertEqual(client["redirectURIs"], [f"https://{dashboard['host']}/oauth/callback"])
                self.assertEqual(client["scopeRestrictions"], [{"literals": ["user:info", "user:check-access"]}])
                self.assertEqual(client["metadata"]["ownerReferences"], [{
                    "apiVersion": "v1", "kind": "Namespace", "name": seat, "uid": f"{seat}-uid",
                }])
                self.assertTrue(secret["immutable"])
                self.assertEqual(b64decode(secret["data"]["client-secret"]).decode(), client["secret"])
                credentials.add(client["secret"])
        self.assertEqual(len(credentials), 4)
        baseline = copy.deepcopy(api.objects)
        OAUTH["provision"](api, SEATS)
        self.assertEqual(api.objects, baseline)

    def test_retry_recovers_a_secret_using_the_registered_client(self):
        api = Kubernetes()
        seat = "adnr-demo-user1"
        dashboard = SEATS[seat]["frontend"]
        api.unavailable = f"{NAMESPACES}/{seat}/secrets"
        with self.assertRaisesRegex(StatusError, "HTTP 503"):
            OAUTH["provision"](api, SEATS)
        client = api.objects[f"{CLIENTS}/{dashboard['id']}"]
        api.unavailable = None
        OAUTH["provision"](api, SEATS)
        secret = api.objects[f"{NAMESPACES}/{seat}/secrets/{dashboard['secretName']}"]
        self.assertEqual(b64decode(secret["data"]["client-secret"]).decode(), client["secret"])

    def test_does_not_adopt_a_client_owned_by_a_different_namespace(self):
        api = Kubernetes()
        client_path = f"{CLIENTS}/{SEATS['adnr-demo-user1']['frontend']['id']}"
        api.objects[client_path] = {"metadata": {}, "secret": "some-other-credential"}
        with self.assertRaisesRegex(RuntimeError, "does not match the dashboard registration"):
            OAUTH["provision"](api, SEATS)
        self.assertEqual(len(api.objects), 3)


if __name__ == "__main__":
    unittest.main()
