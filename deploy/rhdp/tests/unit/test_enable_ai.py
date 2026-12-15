"""Exercise the bootstrap Job's Kubernetes requests without a cluster."""
import json
import runpy
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

HOOK = Path(__file__).resolve().parents[4] / "deploy/rhdp/files/enable-ai.py"


class EnableAITest(unittest.TestCase):
    def setUp(self):
        self.main = runpy.run_path(str(HOOK))["main"]
        self.dsc = {
            "metadata": {"generation": 4},
            "spec": {"components": {
                "dashboard": {"managementState": "Managed"},
                "kserve": {"managementState": "Managed", "rawDeploymentServiceConfig": "Headed"},
                "llamastackoperator": {"managementState": "Removed"},
            }},
            "status": {"observedGeneration": 4, "conditions": [
                {"type": "KserveReady", "status": "False"},
                {"type": "LlamaStackOperatorReady", "status": "False"},
            ]},
        }
        self.patches = []
        self.api_ready = False

    def request(self, path, payload=None):
        if path == "/apis/datasciencecluster.opendatahub.io/v2/datascienceclusters/default-dsc":
            if payload is not None:
                self.patches.append(payload)
                for name, fields in payload["spec"]["components"].items():
                    self.dsc["spec"]["components"][name].update(fields)
                self.dsc["metadata"]["generation"] += 1
            return self.dsc
        self.assertIsNone(payload)
        self.assertEqual(path, "/apis/serving.kserve.io/v1beta1")
        return {"resources": [{"name": "inferenceservices"}] if self.api_ready else []}

    def test_partial_install_then_repeat_sync(self):
        self.dsc["spec"]["components"]["kserve"]["managementState"] = "Removed"

        def advance():
            self.dsc["status"]["observedGeneration"] = 5
            yield
            self.dsc["status"]["conditions"][0]["status"] = "True"
            yield
            self.api_ready = True
            yield

        progress = advance()
        with patch.dict(self.main.__globals__, request=self.request), \
                patch("time.sleep", side_effect=lambda _: next(progress)) as sleep:
            self.main()
            self.main()
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(self.patches, [{"spec": {"components": {"kserve": {"managementState": "Managed"}}}}])
        components = self.dsc["spec"]["components"]
        self.assertEqual(components["kserve"]["rawDeploymentServiceConfig"], "Headed")
        self.assertEqual(components["llamastackoperator"], {"managementState": "Removed"})

    def test_ready_without_legacy_component_or_api(self):
        del self.dsc["spec"]["components"]["llamastackoperator"]
        self.dsc["status"]["conditions"] = [{"type": "KserveReady", "status": "True"}]
        self.api_ready = True
        with patch.dict(self.main.__globals__, request=self.request), patch("time.sleep") as sleep:
            self.main()
        self.assertEqual(self.patches, [])
        sleep.assert_not_called()

    def test_merge_patch_transport(self):
        body = {"spec": {"components": {"kserve": {"managementState": "Managed"}}}}
        client = self.main.__globals__
        with patch.object(Path, "read_text", return_value="fixture-token"), \
                patch("ssl.create_default_context") as tls, \
                patch.dict(client, urlopen=Mock(return_value=BytesIO(b"{}"))):
            client["request"](client["DSC"], body)
            req = client["urlopen"].call_args.args[0]
            self.assertEqual(req.get_method(), "PATCH")
            self.assertEqual(req.full_url, "https://kubernetes.default.svc" + client["DSC"])
            self.assertEqual(req.get_header("Content-type"), "application/merge-patch+json")
            self.assertEqual(req.get_header("Authorization"), "Bearer fixture-token")
            self.assertEqual(json.loads(req.data), body)
            tls.assert_called_once_with(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")

    def test_unsupported_patch_fails_with_the_api_reason(self):
        self.dsc["spec"]["components"]["kserve"]["managementState"] = "Removed"
        error = HTTPError("https://cluster/default-dsc", 422, "Rejected", {}, BytesIO(json.dumps(
            {"message": "Unsupported component"}).encode()))
        with patch.dict(self.main.__globals__, request=Mock(side_effect=[self.dsc, error])), \
                self.assertRaisesRegex(SystemExit, "422.*Unsupported component"):
            self.main()

    def test_dsc_creation_race_and_timeout(self):
        missing = HTTPError("https://cluster/default-dsc", 404, "Not Found", {}, BytesIO(b""))
        with patch.dict(self.main.__globals__, request=Mock(side_effect=missing)), \
                patch("time.sleep") as sleep, patch("time.monotonic", side_effect=[0, 1, 1200]), \
                self.assertRaisesRegex(SystemExit, "Timed out.*404"):
            self.main()
        sleep.assert_called_once()


if __name__ == "__main__":
    unittest.main()
