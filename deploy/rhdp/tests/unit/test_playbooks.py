# /// script
# requires-python = ">=3.10,<3.13"
# dependencies = ["ansible-core==2.16.20"]
# ///
"""Run the FSC playbooks against a local TLS Kubernetes API fixture."""

import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4] / "deploy/rhdp/files/playbooks"


class PlaybookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ansible = shutil.which("ansible-playbook")
        if not cls.ansible:
            raise RuntimeError("ansible-playbook not found: install uv (the suite pulls ansible-core via `uv run --script`) or ansible-core")
        cls.directory = tempfile.TemporaryDirectory(prefix="adnr-playbooks-")
        cls.tmp = Path(cls.directory.name)
        config = cls.tmp / "openssl.cnf"
        config.write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n"
            "[dn]\nCN=localhost\n[v3]\nsubjectAltName=DNS:localhost\nbasicConstraints=critical,CA:TRUE\n"
        )
        cls.cert, cls.key = cls.tmp / "ca.crt", cls.tmp / "server.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-config",
                str(config),
                "-out",
                str(cls.cert),
                "-keyout",
                str(cls.key),
            ],
            check=True,
            capture_output=True,
        )
        cls.state = {"data": {"status": "degraded"}}
        cls.patches = []
        cls.rollout_checks = 0

        class Handler(BaseHTTPRequestHandler):
            def handle_request(self, change=False):
                deployment = self.path == "/apis/apps/v1/namespaces/seat-alpha-edge/deployments/edge-nginx"
                allowed = deployment or self.path == "/api/v1/namespaces/seat-alpha-edge/configmaps/adnr-ran-state"
                allowed = allowed and self.headers.get("Authorization") == "Bearer TARGET_TOKEN_SENTINEL"
                if not allowed:
                    self.send_error(403)
                    return
                if change:
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if not deployment:
                        cls.state["data"].update(body["data"])
                    cls.patches.append(body)
                    if deployment:
                        cls.rollout_checks = 0
                elif deployment and cls.patches:
                    cls.rollout_checks += 1
                replicas = 3 if deployment and any(p.get("spec", {}).get("replicas") == 3 for p in cls.patches) else 1
                data = json.dumps({"metadata": {"generation": 2}, "spec": {"replicas": replicas},
                    "status": {"observedGeneration": 2, "updatedReplicas": replicas, "availableReplicas": replicas,
                               "replicas": replicas + int(cls.rollout_checks == 1)}}
                    if deployment else cls.state).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.handle_request()

            def do_PATCH(self):
                self.handle_request(change=True)

            def log_message(self, *args):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, cls.key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.directory.cleanup()

    def run_playbook(self, name, namespace="seat-alpha-edge"):
        env = dict(os.environ)
        env.update(
            K8S_AUTH_HOST=f"https://localhost:{self.server.server_port}",
            K8S_AUTH_API_KEY="TARGET_TOKEN_SENTINEL",
            K8S_AUTH_SSL_CA_CERT=str(self.cert),
            ANSIBLE_LOCAL_TEMP=str(self.tmp / "ansible-tmp"),
            ANSIBLE_REMOTE_TEMP=str(self.tmp / "ansible-remote"),
            ANSIBLE_NOCOLOR="1",
        )
        variables = {
            "lab_namespace": namespace, "deployment_name": "edge-nginx", "edge_namespace": namespace,
            "namespace": namespace, "remediation_action": name,
            "incident_id": "incident-123",
            "root_cause_category": "Antenna Failure",
        }
        return subprocess.run(
            [self.ansible, "-i", "localhost,", str(ROOT / ("ran.yml" if name.startswith("ran-") else "network.yml")), "-e", json.dumps(variables)],
            env=env,
            cwd=self.tmp,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_ran_job_verifies_the_simulator_patch_response(self):
        result = self.run_playbook("ran-cell-recovery")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state["data"]["status"], "healthy")
        self.assertEqual(self.state["data"]["last_action"], "ran-cell-recovery")
        self.assertEqual(self.state["data"]["incident_id"], "incident-123")
        self.assertNotIn("TARGET_TOKEN_SENTINEL", result.stdout + result.stderr)

    def test_rejected_target_fails_instead_of_reporting_success(self):
        count = len(self.patches)
        result = self.run_playbook("ran-buffer-relief", namespace="another-seat")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.patches), count)
        self.assertNotIn("TARGET_TOKEN_SENTINEL", result.stdout + result.stderr)

    def test_real_network_playbook_actions(self):
        for name in ("restart-nginx", "scale-up-workers"):
            result = self.run_playbook(name)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertGreaterEqual(self.rollout_checks, 2)
            spec = self.patches[-1]["spec"]
            self.assertIn("kubectl.kubernetes.io/restartedAt", spec["template"]["metadata"]["annotations"])
            if name == "scale-up-workers":
                self.assertEqual(spec["replicas"], 3)
                self.assertEqual(spec["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"], "512Mi")


if __name__ == "__main__":
    unittest.main()
