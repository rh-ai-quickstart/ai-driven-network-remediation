# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Offline contract checks for deploy/rhdp (no cluster, no AAP controller).

Gates the Dedicated FSC wrapper: render-time validation, sync-wave Jobs,
installer make-deploy flags, and seat AAP objects the Showroom depends on.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy/rhdp"
NAMESPACE = "openshift-gitops"

# Same make-deploy shape install.sh exports for Dedicated FSC (Kind uses AAP mock).
RHDP_MAKE = (
    "ENABLE_NETWORK_REMEDIATION=true",
    "ENABLE_TELCO_ORAN=false",
    "ENABLE_AAP_MOCK=true",
    "ENABLE_SERVICENOW_MOCK=true",
    "ENABLE_LIGHTSPEED=false",
    "ENABLE_CPU_DEMO=true",
    "ENABLE_LOKISTACK=false",
    "CLUSTER_COUNT=1",
    "EDGE_GITOPS=helm",
    "NAMESPACE=hub",
    "EDGE_NAMESPACE=dark-noc-edge",
    "FRONTEND_AUTH_ENABLED=true",
    "ROUTES_ENABLED=false",
    "RELEASE=hub",
    "SPOKES_GENERATED=/dev/null",
    "REGISTRY=quay.io/rh-ai-quickstart",
    "VERSION=0.1.5",
    "ADNR_LLM_ID=m",
    "ADNR_LLM_URL=https://maas.example.invalid/v1",
    "ADNR_LLM_TOKEN=t",
    "HELM_EXTRA_ARGS="
    "--set llama-stack.managedByOperator=false "
    "--set llama-stack.fullnameOverride=llamastack-service "
    "--set s4.route.enabled=false "
    "--set kafka.kafka.externalRoute.enabled=false "
    "--set-string kafka.kafka.storage.storageClass=standard "
    "--set network.aapCredential.enabled=false",
)

BASE = {
    "litemaas": {
        "enabled": True,
        "apiUrl": "https://maas.example.invalid/v1",
        "apiKey": "test-key",
        "model": "llama-scout-17b",
    },
    "aap": {"url": "https://aap.example.invalid", "consoleUser": "demo-user"},
    "deployer": {"domain": "apps.example.invalid"},
}


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT)


def helm_template(values: dict, *extra: str) -> list[dict]:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
        yaml.safe_dump(values, handle)
        path = handle.name
    try:
        text = run(
            "helm",
            "template",
            "field-content",
            str(CHART),
            "-n",
            NAMESPACE,
            "-f",
            path,
            *extra,
        )
    except subprocess.CalledProcessError as exc:
        raise AssertionError(exc.output) from exc
    return [doc for doc in yaml.safe_load_all(text) if doc]


def helm_fails(values: dict, needle: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
        yaml.safe_dump(values, handle)
        path = handle.name
    result = subprocess.run(
        ["helm", "template", "field-content", str(CHART), "-n", NAMESPACE, "-f", path],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, "expected helm template to fail"
    assert needle in result.stderr or needle in result.stdout, result.stderr or result.stdout


def by_kind(objects: list[dict], kind: str) -> list[dict]:
    return [o for o in objects if o.get("kind") == kind]


def named(objects: list[dict], kind: str, name: str, namespace: str | None = None) -> dict:
    for obj in objects:
        if obj.get("kind") != kind or obj["metadata"]["name"] != name:
            continue
        if namespace is not None and obj["metadata"].get("namespace") != namespace:
            continue
        return obj
    raise AssertionError(f"missing {kind}/{name}" + (f" in {namespace}" if namespace else ""))


def wave(obj: dict) -> int:
    return int(obj["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0"))


class RhdpContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run("helm", "lint", str(CHART))
        cls.objects = helm_template(BASE)
        cls.script = named(cls.objects, "ConfigMap", "adnr-installer-script", "adnr-installer")["data"][
            "install.sh"
        ]

    def test_rejects_shared_and_incomplete_orders(self):
        helm_fails({**BASE, "multi_user": {"users": [{"username": "user1"}]}}, "Shared")
        bad = {**BASE, "aap": {"url": ""}}
        helm_fails(bad, "aap.url")
        half = {
            **BASE,
            "ran": {"detectUrl": "https://detect.example/v1/detect", "classifyUrl": ""},
        }
        helm_fails(half, "ran.detectUrl")
        no_maas = {
            "aap": BASE["aap"],
            "deployer": BASE["deployer"],
            "litemaas": {"enabled": False},
            "llm": {"url": "", "id": "", "token": ""},
        }
        helm_fails(no_maas, "language model")

    def test_sync_waves_run_bootstrap_install_then_provision(self):
        jobs = {j["metadata"]["name"]: j for j in by_kind(self.objects, "Job")}
        self.assertEqual(
            set(jobs),
            {"hub-aap-bootstrap", "adnr-installer", "hub-aap-provision"},
        )
        self.assertEqual(wave(jobs["hub-aap-bootstrap"]), 0)
        self.assertEqual(wave(jobs["adnr-installer"]), 2)
        self.assertEqual(wave(jobs["hub-aap-provision"]), 3)
        self.assertLess(wave(named(self.objects, "Namespace", "hub")), wave(jobs["hub-aap-bootstrap"]))

    def test_installer_keeps_make_deploy_as_source_of_truth(self):
        job = named(self.objects, "Job", "adnr-installer", "adnr-installer")
        env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["AAP_URL"], "https://aap.example.invalid")
        self.assertEqual(env["DEPLOYER_DOMAIN"], "apps.example.invalid")
        self.assertEqual(env["APP_IMAGE_VERSION"], "0.1.5")
        self.assertEqual(env["APP_IMAGE_REGISTRY"], "quay.io/rh-ai-quickstart")
        self.assertIn("make --silent deploy", self.script)
        self.assertIn("ENABLE_AAP_MOCK=false", self.script)
        self.assertIn("AAP_SECRET_NAME=adnr-aap-access", self.script)
        self.assertIn("ENABLE_LIGHTSPEED=true", self.script)
        self.assertIn("ENABLE_CPU_DEMO=true", self.script)
        self.assertIn("llama-stack.managedByOperator=false", self.script)
        self.assertIn("network.aapCredential.enabled=false", self.script)
        self.assertIn("pending-install", self.script)
        self.assertIn("helm uninstall", self.script)

    def test_installer_is_cluster_admin_on_dedicated_only(self):
        binding = named(self.objects, "ClusterRoleBinding", "adnr-installer-cluster-admin")
        self.assertEqual(binding["roleRef"]["name"], "cluster-admin")
        self.assertEqual(
            binding["subjects"],
            [{"kind": "ServiceAccount", "name": "adnr-installer", "namespace": "adnr-installer"}],
        )

    def test_seat_aap_objects_for_showroom(self):
        named(self.objects, "Secret", "adnr-aap-access", "hub")
        named(self.objects, "Secret", "adnr-aap-console", "hub")
        named(self.objects, "Secret", "adnr-aap-target", "hub")
        named(self.objects, "Secret", "adnr-lightspeed", "aap")
        route = named(self.objects, "Route", "adnr-lightspeed", "aap")
        self.assertEqual(route["spec"]["host"], "adnr-lightspeed.apps.example.invalid")
        self.assertEqual(route["spec"]["path"], "/v1/query")
        named(self.objects, "RoleBinding", "aap-console-viewer", "hub")
        provision = named(self.objects, "ConfigMap", "hub-aap-provision", "hub")
        self.assertIn("rhdp/network.yml", provision["data"]["provision.py"])
        self.assertIn("network.yml", provision["data"])
        self.assertIn("ran.yml", provision["data"])

    def test_lightspeed_route_np_does_not_replace_hub_chart_policy(self):
        # Hub→Lightspeed comes from network chart; RHDP only opens the Route.
        policy = named(self.objects, "NetworkPolicy", "adnr-lightspeed", "aap")
        peers = policy["spec"]["ingress"][0]["from"]
        self.assertEqual(
            peers,
            [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "openshift-ingress"}}}],
        )

    def test_console_binding_optional(self):
        values = {**BASE, "aap": {"url": BASE["aap"]["url"], "consoleUser": ""}}
        objects = helm_template(values)
        names = {
            (o["kind"], o["metadata"]["name"], o["metadata"].get("namespace"))
            for o in objects
            if o["metadata"]["name"] == "aap-console-viewer"
        }
        self.assertEqual(names, set())

    def test_ran_urls_pass_through_to_installer(self):
        values = {
            **BASE,
            "ran": {
                "detectUrl": "https://detect.example/v1/detect",
                "classifyUrl": "https://classify.example/v1/classify",
            },
        }
        objects = helm_template(values)
        job = named(objects, "Job", "adnr-installer", "adnr-installer")
        env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual(env["RAN_DETECT_URL"], "https://detect.example/v1/detect")
        self.assertEqual(env["RAN_CLASSIFY_URL"], "https://classify.example/v1/classify")


class RhdpMakeDryRunTests(unittest.TestCase):
    """Dry-run the make deploy path FSC's installer Job would invoke."""

    @classmethod
    def setUpClass(cls):
        env = {
            "PATH": os.environ["PATH"],
            "TMPDIR": tempfile.gettempdir(),
            "HOME": os.environ.get("HOME", "/tmp"),
        }
        result = subprocess.run(
            ["make", "--no-print-directory", "-n", "helm-install", *RHDP_MAKE],
            cwd=ROOT,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        lines = [
            line
            for line in result.stdout.replace("\\\n", " ").splitlines()
            if "helm upgrade --install hub hub/helm" in line
        ]
        assert lines, result.stdout
        cls.helm_line = lines[-1]
        cls.args = shlex.split(cls.helm_line)

    def test_make_emits_rhdp_helm_overrides(self):
        joined = " ".join(self.args)
        self.assertIn("llama-stack.managedByOperator=false", joined)
        self.assertIn("llama-stack.fullnameOverride=llamastack-service", joined)
        self.assertIn("network.aapCredential.enabled=false", joined)
        self.assertIn("s4.route.enabled=false", joined)
        self.assertIn("kafka.kafka.externalRoute.enabled=false", joined)
        self.assertIn("global.aapMock.enabled=true", joined)
        self.assertIn("global.frontendAuth.enabled=true", joined)
        self.assertIn("network.edgeRbac.enabled=", joined)

    def test_installer_script_matches_dry_run_contract(self):
        # Live FSC uses real AAP; Kind smoke uses mock. Both must disable the
        # org-1 credential hook and run Llama Stack as a Deployment.
        script = (CHART / "files/install.sh").read_text()
        self.assertIn("network.aapCredential.enabled=false", script)
        self.assertIn("llama-stack.managedByOperator=false", script)
        self.assertIn("make --silent deploy", script)


if __name__ == "__main__":
    unittest.main()
