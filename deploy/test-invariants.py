"""Red-green unit tests for deploy/rhdp_invariants.py: each invariant passes on a
healthy object set and fails on the bug it exists to catch. No helm, no cluster."""
import copy
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import importlib.util  # noqa: E402
import rhdp_invariants as inv  # noqa: E402

_spec = importlib.util.spec_from_file_location("argo", Path(__file__).with_name("check-argo-apps.py"))
argo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(argo)

ROOT = Path(__file__).resolve().parents[1]
NS = "seat"


def meta(name, **notes):
    return {"name": name, "namespace": NS, **({"annotations": notes} if notes else {})}


def workload(kind, name, labels=None, containers=None, **spec):
    return {"kind": kind, "metadata": meta(name), "spec": {"template": {
        "metadata": {"labels": labels or {"app": name}},
        "spec": {"containers": containers or [{"name": "c", "image": "i"}], **spec}}}}


def job(name, **notes):
    return {"kind": "Job", "metadata": meta(name, **notes), "spec": {"template": {
        "metadata": {}, "spec": {"containers": [{"name": "c", "image": "i"}]}}}}


def healthy():
    return [
        workload("Deployment", "web", containers=[{"name": "c", "image": "i",
                 "env": [{"name": "K", "valueFrom": {"secretKeyRef": {"name": "key", "key": "k"}}}]}],
                 serviceAccountName="web", volumes=[{"name": "v", "configMap": {"name": "cfg"}}]),
        {"kind": "Service", "metadata": meta("web"), "spec": {"selector": {"app": "web"}}},
        {"kind": "Secret", "metadata": meta("key")},
        {"kind": "ConfigMap", "metadata": meta("cfg")},
        {"kind": "ServiceAccount", "metadata": meta("web")},
        job("gitea-init", **{"helm.sh/hook": "post-install,post-upgrade", "helm.sh/hook-weight": "3"}),
        job("seat-provision", **{inv.HOOK: "PostSync", inv.WAVE: "5"}),
    ]


class Invariants(unittest.TestCase):
    def test_healthy_set_is_green(self):
        inv.check_seat_objects(healthy())
        inv.hook_needs(healthy(), "-provision", "gitea-init")

    def red(self, mutate, check, message):
        objects = copy.deepcopy(healthy())
        mutate(objects)
        with self.assertRaisesRegex(AssertionError, message):
            check(objects)

    def test_duplicate_deployment_is_red(self):  # #244 RepeatedResourceWarning
        self.red(lambda o: o.append(copy.deepcopy(o[0])), inv.unique_resources, "rendered twice")

    def test_service_selector_mismatch_is_red(self):  # #244 llamastack labels
        self.red(lambda o: o[1]["spec"].update(selector={"app": "llamastack"}), inv.selectors_match, "carries those labels")

    def test_missing_secret_is_red(self):
        self.red(lambda o: o.remove(o[2]), inv.resolve_references, "Secret/key")

    def test_missing_serviceaccount_is_red(self):
        self.red(lambda o: o.remove(o[4]), inv.resolve_references, "ServiceAccount/web")

    def test_bad_shell_script_is_red(self):  # #244 init container script
        def mutate(objects):
            objects[0]["spec"]["template"]["spec"]["containers"][0]["command"] = ["bash", "-c", "for x in ; do"]
        self.red(mutate, inv.shell_scripts_parse, "script")

    def test_long_namespace_is_red(self):
        self.red(lambda o: o.append({"kind": "Namespace", "metadata": {"name": "a" * 64}}), inv.valid_names, "invalid DNS label")

    def test_provision_before_token_producer_is_red(self):  # #242 deadlock
        def mutate(objects):
            objects[-1]["metadata"]["annotations"] = {inv.HOOK: "Sync", inv.WAVE: "2"}
        self.red(mutate, lambda o: inv.hook_needs(o, "-provision", "gitea-init"), "deadlock the Sync phase")

    def test_provision_wave_not_after_producer_is_red(self):
        def mutate(objects):
            objects[-1]["metadata"]["annotations"][inv.WAVE] = "3"
        self.red(mutate, lambda o: inv.hook_needs(o, "-provision", "gitea-init"), "must run after")

    def test_cluster_dump_contract(self):
        seat = healthy() + [{"kind": "StatefulSet", "metadata": meta("gitea"), "spec": healthy()[0]["spec"]}]
        self.assertEqual(inv.check_cluster(seat), [NS])
        broken = [o for o in seat if o["kind"] != "Secret"]
        with self.assertRaisesRegex(AssertionError, "Secret/key"):
            inv.check_cluster(broken)
        with self.assertRaisesRegex(AssertionError, "no seat namespace"):
            inv.check_cluster(healthy())


class ArgoApps(unittest.TestCase):
    def app(self, *conditions):
        return {"metadata": {"name": "seat-hub"}, "status": {
            "sync": {"revision": "abc"}, "conditions": [{"type": c, "message": "m"} for c in conditions]}}

    def test_clean_apps_are_green(self):
        self.assertEqual(argo.check([self.app(), self.app()], 2), 2)

    def test_repeated_resource_warning_is_red(self):  # #244 as Argo CD reports it
        with self.assertRaisesRegex(AssertionError, "RepeatedResourceWarning"):
            argo.check([self.app("RepeatedResourceWarning")], 1)

    def test_comparison_error_and_missing_revision_are_red(self):
        with self.assertRaisesRegex(AssertionError, "ComparisonError"):
            argo.check([self.app("ComparisonError")], 1)
        with self.assertRaisesRegex(AssertionError, "never generated"):
            argo.check([{"metadata": {"name": "x"}, "status": {}}], 1)

    def test_too_few_apps_is_red(self):
        with self.assertRaisesRegex(AssertionError, "expected at least 8"):
            argo.check([self.app()], 8)


class NoForkReferences(unittest.TestCase):
    """Fixtures, charts and scripts must point at the upstream repository, never a personal
    fork or a fork-only branch: an order or CI run would then deploy someone's fork."""

    UPSTREAM = "rh-ai-quickstart/ai-driven-network-remediation"
    # Historical links to other people's CI runs are documentation, not deployment inputs.
    ALLOWED_PATHS = ("docs/model-runs/",)
    FORK_ONLY_BRANCHES = ("rhdp-integrated", "rhdp-deploy", "rhdp-onboarding")

    def tracked(self, pattern):
        out = subprocess.run(["git", "grep", "-nIE", pattern, "--", "."], cwd=ROOT, text=True, capture_output=True)
        return [l for l in out.stdout.splitlines() if not l.startswith(self.ALLOWED_PATHS)]

    def test_no_personal_fork_urls(self):
        found = [l for l in self.tracked(r"github\.com[/:][A-Za-z0-9_.-]+/ai-driven-network-remediation")
                 if self.UPSTREAM not in l]
        self.assertEqual(found, [], "point these at " + self.UPSTREAM)

    def test_no_fork_only_branches(self):
        found = self.tracked("|".join(rf"(revision|targetRevision|branch|ref)[\"': =]+{b}\b" for b in self.FORK_ONLY_BRANCHES))
        self.assertEqual(found, [], "fork-only branches do not exist upstream; use main")


if __name__ == "__main__":
    unittest.main()
