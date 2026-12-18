# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Render the Shared RHDP FSC parent and its child charts without a cluster.

Where each fixed bug is locked in (all run by `make rhdp-contract-tests`):
  #242 seats from user.count      -> the 1/2/prefixed cases and check_seat_matrix below
  #242 provision as PostSync      -> check_aap_order, invariants.hook_needs
  #243 custom seat prefixes       -> the learner / "2" / explicit-user1 cases, matrix rejections
  #244 duplicate llamastack       -> single-source assertion and cross-Application duplicate
                                     check in check_seat, invariants.unique_resources
  #244 apiToken bad substitution  -> check_model_probe runs the real wait-for-models script
  MaaS key reuse across seats     -> one adnr-maas Secret per seat in main()
  seat-scoped AAP execution env   -> deploy/rhdp/tests/unit/test_aap.py
"""
from base64 import b64decode
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import invariants as inv

ROOT = Path(__file__).resolve().parents[4]
CHART = ROOT / "deploy/rhdp"
NAMESPACE = "openshift-gitops"
# Child objects Argo CD tracks per seat. 75 today; growth multiplies across every seat
# (the 5-seat order already OOMKilled a 2Gi application-controller), so raising this
# must be a conscious, reviewed change.
SEAT_OBJECT_BUDGET = 80


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True)


def render(name, chart, namespace, values):
    text = run("helm", "template", name, chart, "-n", namespace, "-f", values)
    return [doc for doc in yaml.safe_load_all(text) if doc]


def write_values(path, values):
    path.write_text(yaml.safe_dump(values))
    return path


def schema_check(objects, temp, label):
    """Validate rendered objects against the Kubernetes OpenAPI schemas with kubeconform.

    CRDs without a published schema (Argo CD, KServe, Routes) are skipped, everything
    core is strict. CI sets RHDP_REQUIRE_KUBECONFORM=1 so a missing binary is an error.
    """
    if not shutil.which("kubeconform"):
        assert not os.environ.get("RHDP_REQUIRE_KUBECONFORM"), "kubeconform is required but not installed"
        print(f"SKIP kubeconform ({label}): binary not installed")
        return
    dump = temp / f"{label}-schema.yaml"
    dump.write_text(yaml.safe_dump_all(objects))
    result = subprocess.run(["kubeconform", "-strict", "-ignore-missing-schemas", "-summary", str(dump)],
                            capture_output=True, text=True)
    assert result.returncode == 0, f"kubeconform ({label}): {result.stdout}{result.stderr}"


def check_seat_access(objects, hub, resources, dashboards):
    edge = hub + "-edge"
    policies = {(o["metadata"]["namespace"], o["metadata"]["name"]): o["spec"]
                for o in objects if o["kind"] == "NetworkPolicy"}
    for ns in (hub, edge):
        default = policies[ns, "isolate-seat"]
        assert default["podSelector"] == {} and default["ingress"] == []
    assert policies[hub, "hub-internal"]["ingress"] == [{"from": [{"podSelector": {}}]}]
    routes = policies[hub, "dashboard-routes"]
    assert routes["ingress"] == [{
        "from": [{"namespaceSelector": {"matchLabels": {"policy-group.network.openshift.io/ingress": ""}}}],
        "ports": [{"protocol": "TCP", "port": 8888}],
    }]
    selector = routes["podSelector"]["matchExpressions"][0]
    for component, client in dashboards.items():
        name = f"hub-{component}"
        pod = resources["Deployment", hub, name]["spec"]["template"]
        assert pod["metadata"]["labels"][selector["key"]] in selector["values"]
        assert resources["Service", hub, name]["spec"]["ports"][0]["targetPort"] == 8888
        oauth = next(container for container in pod["spec"]["containers"] if container["name"] == "oauth-proxy")
        assert resources["Route", hub, name]["spec"]["host"] == client["host"]
        assert {f"--client-id={client['id']}", f"--redirect-url=https://{client['host']}/oauth/callback",
                "--proxy-prefix=/oauth", "--client-secret-file=/var/run/secrets/dashboard-oauth/client-secret"} <= set(oauth["args"])
        assert not any(arg.startswith("--openshift-service-account=") for arg in oauth["args"])
        assert oauth["volumeMounts"] == [{
            "name": "dashboard-oauth", "mountPath": "/var/run/secrets/dashboard-oauth", "readOnly": True,
        }]
        assert pod["spec"]["volumes"] == [{"name": "dashboard-oauth", "secret": {"secretName": client["secretName"]}}]
        assert all("volumeMounts" not in container for container in pod["spec"]["containers"] if container["name"] != "oauth-proxy")
        prefix = "--openshift-sar="
        review = next(arg.removeprefix(prefix) for arg in oauth["args"] if arg.startswith(prefix))
        assert json.loads(review) == {"resource": "namespaces", "verb": "get", "resourceName": hub}
    role = next(o for o in objects if o["kind"] == "Role" and
                o["metadata"]["namespace"] == edge and o["metadata"]["name"] == "adnr-network-mcp")
    assert any(rule.get("resourceNames") == ["edge-nginx"] and {"patch", "watch"} <= set(rule["verbs"])
               for rule in role["rules"] if "deployments" in rule["resources"])


def app_sources(app):
    spec = app["spec"]
    return spec["sources"] if "sources" in spec else [spec["source"]]


def check_seat(objects, namespace, model_namespace, secret_name, temp, charts, api_key, dashboards):
    project = next(o["spec"] for o in objects if o["kind"] == "AppProject" and o["metadata"]["name"] == namespace)
    destinations = {d["namespace"] for d in project["destinations"]}
    assert destinations == {namespace, namespace + "-edge"}
    apps = [o for o in objects if o["kind"] == "Application" and o["spec"]["project"] == namespace]
    assert {app_sources(a)[0]["helm"]["releaseName"] for a in apps} == {"edge", "hub", "mcp", "cpu"}
    resources = {}
    for app in apps:
        dest = app["spec"]["destination"]["namespace"]
        sources = app_sources(app)
        name = sources[0]["helm"]["releaseName"]
        # Argo CD does not let a later source win: two sources that render the same
        # kind/namespace/name raise RepeatedResourceWarning and stall the whole sync
        # (#244), so every seat Application must be a single source.
        assert len(sources) == 1, (name, "sources", len(sources))
        source = sources[0]
        assert dest in destinations and source["repoURL"] in project["sourceRepos"]
        assert source["helm"]["releaseName"] == name
        values = temp / f"{namespace}-{name}.yaml"
        values.write_text(source["helm"]["values"])
        # #244 deliberately passes the order key to llama-stack as a literal apiToken
        # (the chart's init container cannot expand ${env.X}); no other app may carry it.
        assert name == "hub" or api_key not in values.read_text(), name
        rendered = render(name, charts[name], dest, values)
        seen = set()
        for obj in rendered:
            ns = obj["metadata"].get("namespace", dest)
            key = (obj["kind"], ns, obj["metadata"]["name"])
            assert ns == dest
            assert obj["kind"] not in {"Namespace", "ClusterRole", "ClusterRoleBinding"}, key
            assert key not in seen, ("duplicate inside one chart", key)
            # The same object from two Applications of one seat is also fatal.
            assert key not in resources, ("duplicate across Applications", key)
            seen.add(key)
            obj["metadata"].setdefault("namespace", dest)
            resources[key] = obj
        if name == "hub" and not getattr(check_seat, "probed", False):
            check_seat.probed = True  # one probe is enough; each retry waits 10s
            [llama_pod] = [r for k, r in resources.items() if k[0] == "Deployment" and k[2] == "llamastack-service"]
            [probe] = llama_pod["spec"]["template"]["spec"]["initContainers"]
            check_model_probe(probe["command"], api_key)

    # Generic contract shared with the Kind tier: no cluster needed. The parent chart
    # owns some objects the children consume (ServiceAccounts, adnr-maas), so check
    # the parent render and this seat's children together. The OAuth hook supplies
    # the credential Secrets at runtime from the verified registration plan.
    seat = [o for o in objects if o["metadata"].get("namespace") in (namespace, namespace + "-edge")]
    inv.check_seat_objects(seat + list(resources.values()),
                           external={("Secret", client["secretName"]) for client in dashboards.values()})
    inv.hook_needs(objects + list(resources.values()), "-provision", "gitea-init")
    schema_check(list(resources.values()), temp, namespace + "-children")
    for mcp in ["openshift", "kafka", "aap", "servicenow"]:
        for kind in ["Service", "Deployment"]:
            assert (kind, namespace, "mcp-noc-" + mcp) in resources
    agent = resources["Deployment", namespace, "hub-agent-service"]
    agent_env = agent["spec"]["template"]["spec"]["containers"][0]["env"]
    tools = next(e["value"] for e in agent_env if e["name"] == "ENABLED_MCP_SERVERS")
    assert set(tools.split(",")) == {"noc-openshift", "noc-kafka", "noc-aap", "noc-servicenow"}
    ran = resources["Deployment", namespace, "hub-ran-remediation-service"]
    assert ran["spec"]["template"]["spec"]["containers"][0]["image"] == (
        "quay.io/rh-ai-quickstart/hub-ran-remediation-service:0.1.5"
    )
    def env(name):
        container = resources["Deployment", namespace, name]["spec"]["template"]["spec"]["containers"][0]
        return {e["name"]: e.get("value", e.get("valueFrom")) for e in container["env"]}

    runtime = "adnr-aap-access"
    for deployment in ("hub-ran-remediation-service", "mcp-noc-aap"):
        assert env(deployment)["AAP_URL"] == "https://aap.example.invalid"
        assert env(deployment)["AAP_TOKEN"] == {"secretKeyRef": {
            "name": runtime, "key": "AAP_TOKEN", **({"optional": True} if deployment.startswith("hub-") else {})}}
    assert ("Deployment", namespace, "aap-mock") not in resources
    assert ("StatefulSet", namespace, "gitea") in resources
    gitea_init = resources["Job", namespace, "gitea-init"]["metadata"]["annotations"]
    assert {"post-install", "post-upgrade"} <= set(gitea_init["helm.sh/hook"].split(","))
    assert gitea_init["helm.sh/hook-weight"] == "3"
    assert ("Secret", namespace, "noc-aap-secret") not in resources
    for component in ("edge-fast-path-runner", "edge-fast-path-watcher"):
        assert ("Deployment", namespace + "-edge", component) not in resources
    for deployment, key in (("hub-agent-service", "GRANITE_MODEL_NAME"), ("hub-chatbot-service", "MODEL_NAME"),
                            ("hub-ran-chatbot-service", "MODEL_NAME"), ("hub-ran-rca-service", "GRANITE_MODEL_NAME")):
        assert env(deployment)[key] == "adnr-llm/llama-scout-17b", (deployment, key)
    assert env("hub-agent-service")["LIGHTSPEED_URL"] == "https://adnr-lightspeed-demo.apps.example.invalid"
    assert env("hub-agent-service")["LIGHTSPEED_VERIFY_SSL"] == "true"
    assert env("hub-agent-service")["LIGHTSPEED_TOKEN"]["secretKeyRef"] == {"name": runtime, "key": "api_key"}
    assert env("mcp-noc-aap")["AAP_VERIFY_SSL"] == "true"
    assert env("mcp-noc-aap")["GITEA_URL"] == "http://gitea:3000"
    mcp = resources["Deployment", namespace, "mcp-noc-aap"]["spec"]["template"]["spec"]
    assert any(v.get("secret", {}).get("secretName") == "noc-gitea-secret" for v in mcp["volumes"])
    assert ("Deployment", namespace + "-edge", "microservice-b") in resources
    assert ("Deployment", namespace + "-edge", "edge-nginx") in resources
    kafka = resources["StatefulSet", namespace, "kafka"]["spec"]
    assert kafka["volumeClaimTemplates"][0]["spec"].get("storageClassName") is None
    assert all(kind != "LlamaStackDistribution" for kind, _, _ in resources)
    llama = resources["Deployment", namespace, "llamastack-service"]["spec"]
    service = resources["Service", namespace, "llamastack-service"]["spec"]
    assert service["selector"] == llama["selector"]["matchLabels"]
    assert all(llama["template"]["metadata"]["labels"][k] == v for k, v in service["selector"].items())
    assert ("PersistentVolumeClaim", namespace, "llama-stack-data") in resources
    config = resources["ConfigMap", namespace, "run-config"]["data"]["config.yaml"]
    provider = next(p for p in yaml.safe_load(config)["providers"]["inference"] if p["provider_id"] == "adnr-llm")
    assert provider["config"]["api_token"] in ("${env.ADNR_MAAS_API_KEY}", api_key)
    assert provider["config"]["tls_verify"] is True
    pods = llama["template"]["spec"]
    [probe] = pods["initContainers"]
    assert probe["name"] == "wait-for-models"
    # #244: the probe carries the literal apiToken in its script; the main container
    # reads the same key from the chart's llama-stack-env Secret.
    [main] = pods["containers"]
    assert main["envFrom"] == [{"secretRef": {"name": "llama-stack-env"}}]
    env_secret = resources["Secret", namespace, "llama-stack-env"]
    key = env_secret.get("stringData", {}).get("ADNR_MAAS_API_KEY") or b64decode(env_secret["data"]["ADNR_MAAS_API_KEY"]).decode()
    assert key == api_key
    assert ("Secret", namespace, secret_name) not in resources
    for task, predictor, component in (
        ("detect", "ran-ml-service", "ran-anomaly-detector"),
        ("classify", "ran-rca-ml-service", "ran-rca-service"),
    ):
        deployment = f"hub-{component}"
        url = f"http://{predictor}-predictor.{model_namespace}.svc.cluster.local:8080/v1/{task}"
        assert env(deployment)[f"{task.upper()}_INFERENCE_URL"] == url
        assert resources["Deployment", namespace, deployment]["spec"]["template"]["metadata"]["labels"][
            "app.kubernetes.io/component"
        ] == component
    check_seat_access(objects, namespace, resources, dashboards)
    return len(resources)


def check_shared_predictors(objects, guid, seats):
    namespace = f"adnr-{guid}-models"
    hub_namespaces = [f"adnr-{guid}-{seat}" for seat in seats]
    expected_namespaces = {namespace, *hub_namespaces, *(f"{hub}-edge" for hub in hub_namespaces)}
    assert {o["metadata"]["name"] for o in objects if o["kind"] == "Namespace"} == expected_namespaces
    model_objects = [o for o in objects if o["metadata"].get("namespace") == namespace]
    assert sorted(o["kind"] for o in model_objects) == ["InferenceService", "InferenceService", "NetworkPolicy"]
    [policy] = [o for o in model_objects if o["kind"] == "NetworkPolicy"]
    assert policy["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] == "-1"
    assert policy["spec"] == {
        "podSelector": {},
        "policyTypes": ["Ingress"],
        "ingress": [{
            "from": [{
                "namespaceSelector": {"matchExpressions": [{
                    "key": "kubernetes.io/metadata.name", "operator": "In", "values": hub_namespaces,
                }]},
                "podSelector": {"matchExpressions": [{
                    "key": "app.kubernetes.io/component", "operator": "In",
                    "values": ["ran-anomaly-detector", "ran-rca-service"],
                }]},
            }],
            "ports": [{"protocol": "TCP", "port": 8080}],
        }],
    }
    predictors = {o["metadata"]["name"]: o for o in objects if o["kind"] == "InferenceService"}
    tasks = {"ran-ml-service": "detect", "ran-rca-ml-service": "classify"}
    assert set(predictors) == set(tasks)
    for name, task in tasks.items():
        obj = predictors[name]
        assert obj["metadata"]["namespace"] == namespace
        assert obj["metadata"]["labels"]["networking.kserve.io/visibility"] == "cluster-local"
        container = obj["spec"]["predictor"]["containers"][0]
        assert container["image"] == "quay.io/rh-ai-quickstart/noc-ran-ml-service:0.1.5"
        predictor_env = {e["name"]: e["value"] for e in container["env"]}
        assert predictor_env["TASK"] == task
        assert len(predictor_env["STORAGE_URI"].split(":")[-1]) == 40
        assert {"name": "http", "containerPort": 8080} in container["ports"]
    assert sum(o["kind"] == "InferenceService" for o in objects) == len(tasks)
    return namespace


def check_ai_bootstrap(objects):
    def wave(obj):
        return int(obj["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave", 0))

    jobs = [o for o in objects if o["kind"] == "Job" and o["metadata"]["name"].endswith("-enable-ai")]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync"
    name = job["metadata"]["name"]
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == name
    assert job["metadata"]["namespace"] == NAMESPACE
    assert pod["containers"][0]["args"][0].strip() == (CHART / "files/enable-ai.py").read_text().strip()
    auth = {o["kind"]: o for o in objects if o["metadata"]["name"] == name and o["kind"] != "Job"}
    assert set(auth) == {"ServiceAccount", "ClusterRole", "ClusterRoleBinding"}
    assert all(wave(o) < wave(job) for o in auth.values())
    assert auth["ClusterRoleBinding"]["subjects"] == [{"kind": "ServiceAccount", "namespace": NAMESPACE, "name": name}]
    assert auth["ClusterRoleBinding"]["roleRef"]["name"] == name
    assert auth["ClusterRole"]["rules"][0] == {
        "apiGroups": ["datasciencecluster.opendatahub.io"], "resources": ["datascienceclusters"],
        "resourceNames": ["default-dsc"], "verbs": ["get", "patch"],
    }
    assert auth["ClusterRole"]["rules"][1] == {
        "nonResourceURLs": ["/apis/serving.kserve.io/v1beta1"], "verbs": ["get"],
    }
    assert all(o["kind"] != "DataScienceCluster" for o in objects)
    for obj in objects:
        if obj["kind"] in ("Application", "InferenceService"):
            assert wave(obj) > wave(job)
        if obj["kind"] == "InferenceService":
            assert obj["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "SkipDryRunOnMissingResource=true"


def check_dashboard_oauth(objects, guid, domain, seats):
    name = f"adnr-{guid}-oauth"
    expected = {
        f"adnr-{guid}-{seat}": {
            component: {
                "id": f"hub-{component}-adnr-{guid}-{seat}",
                "host": f"hub-{component}-adnr-{guid}-{seat}.{domain}",
                "secretName": f"hub-{component}-oauth-client",
            }
            for component in ("frontend", "ran-frontend")
        }
        for seat in seats
    }
    [job] = [o for o in objects if o["kind"] == "Job" and o["metadata"]["name"] == name]
    annotations = job["metadata"]["annotations"]
    assert annotations["argocd.argoproj.io/hook"] == "Sync"
    assert int(annotations["argocd.argoproj.io/sync-wave"]) < min(
        int(o["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"])
        for o in objects if o["kind"] == "Application"
    )
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == name
    [env] = pod["containers"][0]["env"]
    assert env["name"] == "DASHBOARD_OAUTH_SEATS"
    assert json.loads(env["value"]) == expected
    [role] = [o for o in objects if o["kind"] == "ClusterRole" and o["metadata"]["name"] == name]
    assert role["rules"] == [
        {"apiGroups": [""], "resources": ["namespaces"], "resourceNames": sorted(expected), "verbs": ["get"]},
        {"apiGroups": ["oauth.openshift.io"], "resources": ["oauthclients"], "verbs": ["create"]},
        {"apiGroups": ["oauth.openshift.io"], "resources": ["oauthclients"], "verbs": ["get"],
         "resourceNames": [client["id"] for dashboards in expected.values() for client in dashboards.values()]},
    ]
    bindings = [o for o in objects if o["kind"] == "RoleBinding" and o["metadata"]["name"] == name]
    assert {o["metadata"]["namespace"] for o in bindings} == set(expected)
    assert all(o["subjects"] == [{"kind": "ServiceAccount", "name": name, "namespace": NAMESPACE}] for o in bindings)
    assert all(o["kind"] != "OAuthClient" for o in objects)
    return expected


def check_model_probe(command, fixture_key):
    requests = []

    class MaaS(BaseHTTPRequestHandler):
        def do_GET(self):
            authenticated = self.headers.get("Authorization") == f"Bearer {fixture_key}"
            requests.append((self.path, authenticated))
            # Simulate a late MaaS endpoint, then accept a correctly authenticated retry.
            status = 503 if len(requests) == 1 else (200 if authenticated else 401)
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), MaaS) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            # The subchart bakes the model URL and apiToken into the script, so point
            # the rendered URL at the local server and run everything else as shipped.
            script = re.sub(r"https?://[^\s#]+/models", f"http://127.0.0.1:{server.server_port}/v1/models", command[-1])
            assert "127.0.0.1" in script, "no model URL found in the wait-for-models script"
            probe = subprocess.run([*command[:-1], script], env={
                **os.environ, "ADNR_MAAS_API_KEY": fixture_key,
                "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
            }, timeout=40, capture_output=True, text=True)
            assert probe.returncode == 0, f"wait-for-models init script failed: {probe.stderr.strip()}"
        finally:
            server.shutdown()
            worker.join()
    assert requests == [("/v1/models", True), ("/v1/models", True)]
    print("The rendered MaaS probe authenticated and retried after a 503.")


def check_aap_order(objects, fixture, seats):
    assert fixture["aap"]["adminPassword"] not in yaml.safe_dump(objects)
    model, = [o for o in objects if o["kind"] == "Secret" and "chatbot_model" in o.get("data", {})]
    assert model["metadata"]["namespace"] == "aap"
    assert {k: b64decode(v).decode() for k, v in model["data"].items()} == {
        "chatbot_model": "llama-scout-17b", "chatbot_token": fixture["litemaas"]["apiKey"],
        "chatbot_url": fixture["litemaas"]["apiUrl"], "chatbot_llm_provider_type": "rhoai_vllm"}
    parent = {(o["kind"], o["metadata"].get("namespace"), o["metadata"]["name"]): o for o in objects}
    for username in seats:
        ns = f"adnr-demo-{username}"
        viewer = parent["Role", ns, "aap-console-viewer"]
        assert viewer["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                    "resourceNames": ["adnr-aap-console"], "verbs": ["get"]}]
        assert parent["RoleBinding", ns, "aap-console-viewer"]["subjects"][0]["name"] == username
        bootstrap = parent["Job", "aap", ns + "-bootstrap"]["metadata"]["annotations"]
        assert bootstrap["argocd.argoproj.io/hook"] == "Sync"
        assert bootstrap["argocd.argoproj.io/sync-wave"] == "0"
        job = parent["Job", ns, ns + "-provision"]
        provision = job["metadata"]["annotations"]
        # Gitea writes the token in a Helm post-install/post-upgrade hook at weight 3.
        assert provision["argocd.argoproj.io/hook"] == "PostSync"
        assert provision["argocd.argoproj.io/sync-wave"] == "5"
        assert job["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
        assert "aap-admin-credentials" not in yaml.safe_dump([o for o in objects if o["metadata"].get("namespace") == ns])


def check_seat_matrix(fixture, temp):
    """Render orders from 1 to 40 seats: names stay valid and unique, cost stays linear,
    and malformed orders are rejected up front rather than half-deployed."""
    totals = {}
    for count in (1, 2, 5, 20, 40):
        order = {**fixture, "guid": "matrix", "user": {"count": count, "prefix": "learner"}}
        objects = render("field-content", CHART, NAMESPACE, write_values(temp / f"matrix-{count}.yaml", order))
        inv.unique_resources(objects)
        inv.valid_names(objects)
        check_shared_predictors(objects, order["guid"], [f"learner{i}" for i in range(1, count + 1)])
        apps = [o for o in objects if o["kind"] == "Application"]
        assert len(apps) == 4 * count, (count, len(apps))
        totals[count] = len(objects)
    per_seat = totals[2] - totals[1]
    assert all(totals[n] == totals[1] + (n - 1) * per_seat for n in totals), f"seat cost is not linear: {totals}"
    for case, order_user, message in [
        ("uppercase prefix", {"count": 2, "prefix": "Learner"}, "lowercase letters"),
        ("underscore prefix", {"count": 2, "prefix": "bad_prefix"}, "lowercase letters"),
        ("overlong prefix", {"count": 1, "prefix": "p" * 50}, "exceeds"),
    ]:
        order = {**fixture, "user": {**fixture["user"], **order_user}}
        rejected = subprocess.run(
            ["helm", "template", "field-content", CHART, "-f", write_values(temp / "reject.yaml", order)],
            capture_output=True, text=True)
        assert rejected.returncode and message in rejected.stderr, (case, rejected.stderr[-200:])
    print(f"Seat matrix passed (objects per seat: {per_seat}).")


def main(temp):
    # Build the same clean hub tree Argo gets. Never borrow local subcharts.
    for key in ["CACHE", "CONFIG", "DATA"]:
        os.environ[f"HELM_{key}_HOME"] = str(temp / key.lower())
    fixture_path = CHART / "pilot.example.yaml"
    fixture = yaml.safe_load(fixture_path.read_text())
    # The provided user1 takes precedence over the generated learner1.
    explicit_order = {**fixture, "user": {**fixture["user"], "prefix": "learner"}}
    explicit = render("field-content", CHART, NAMESPACE, write_values(temp / "explicit.yaml", explicit_order))
    check_aap_order(explicit, explicit_order, ("user1",))
    # Workshop orders can omit the entire multi_user block.
    del fixture["multi_user"]
    one = render("field-content", CHART, NAMESPACE, write_values(temp / "one-seat.yaml", fixture))
    # With user1, a 35-character GUID puts the RAN Route label at exactly 63.
    guid = "g" * 35
    boundary = render("field-content", CHART, NAMESPACE, write_values(temp / "boundary.yaml", {**fixture, "guid": guid}))
    check_dashboard_oauth(boundary, guid, fixture["deployer"]["domain"], ("user1",))
    for setting, message in [
        (f"guid={guid}g", f'Dashboard Route label "hub-ran-frontend-adnr-{guid}g-user1" exceeds 63 characters'),
        ("bases.aap=false", "Select the Ansible Automation Platform base workload"),
        ("litemaas.model=wrong-model", "llama-scout-17b"),
    ]:
        rejected = subprocess.run(
            ["helm", "template", "field-content", CHART, "-f", fixture_path, "--set", setting],
            capture_output=True, text=True,
        )
        assert rejected.returncode and message in rejected.stderr
    apps = {app_sources(o)[0]["helm"]["releaseName"]: app_sources(o)
            for o in one if o["kind"] == "Application"}
    sources = {name: app[0] for name, app in apps.items()}
    # #244: the hub Application is one source. A second source re-rendering the
    # llama-stack Deployment halts the Argo CD sync before Gitea exists.
    assert all(len(a) == 1 for a in apps.values()), f"each seat Application must be a single source: {apps}"
    # Empty quickstart.* falls back to the ordered gitops repo/revision.
    assert sources["hub"]["repoURL"] == fixture["gitops"]["repoURL"]
    assert sources["hub"]["targetRevision"] == fixture["gitops"]["revision"]
    for name in ("edge", "cpu"):
        assert sources[name]["repoURL"] == sources["hub"]["repoURL"]
        assert sources[name]["targetRevision"] == sources["hub"]["targetRevision"]
    # Render children from this working tree (same content the ordered revision carries).
    # Copy hub so a local mcp-servers.tgz under network/charts cannot double-render
    # MCP Services that the separate mcp Application already owns (gitignores *.tgz).
    hub = temp / "hub-helm"
    shutil.copytree(ROOT / "hub/helm", hub, ignore=shutil.ignore_patterns("*.tgz"))
    charts = {
        "hub": hub,
        "edge": ROOT / "edge/helm",
        "cpu": ROOT / "e2e-showcase/cpu-misconfiguration/chart",
    }
    mcp = sources["mcp"]
    run("helm", "repo", "add", "ai-architecture-charts", mcp["repoURL"])
    run("helm", "dependency", "build", charts["hub"])
    run("helm", "pull", mcp["chart"], "--repo", mcp["repoURL"], "--version", mcp["targetRevision"],
        "--untar", "--untardir", temp)
    charts["mcp"] = temp / mcp["chart"]
    # Two-seat RHDP orders inject one LiteMaaS key; model-access copies it into
    # each seat's adnr-maas Secret when existingMaaSSecret is unset.
    fixture["user"]["count"] = 2
    values = write_values(temp / "order.yaml", fixture)
    two = render("field-content", CHART, NAMESPACE, values)
    cases = [(one, ("user1",)), (two, ("user1", "user2"))]
    for prefix, seats in [("learner", ("learner1", "learner2")), ("2", ("21", "22"))]:
        fixture["user"]["prefix"] = prefix
        values = write_values(temp / "prefixed.yaml", fixture)
        cases.append((render("field-content", CHART, NAMESPACE, values), seats))
    schema_check(one, temp, "parent")
    for objects, seats in cases:
        check_ai_bootstrap(objects)
        check_aap_order(objects, fixture, seats)
        model_namespace = check_shared_predictors(objects, fixture["guid"], seats)
        dashboards = check_dashboard_oauth(objects, fixture["guid"], fixture["deployer"]["domain"], seats)
        expected_owners = {f"adnr-demo-{user}{suffix}": user for user in seats for suffix in ("", "-edge")}
        learner_bindings = {o["metadata"]["namespace"]: [s["name"] for s in o["subjects"]]
                            for o in objects if o["kind"] == "RoleBinding" and o["metadata"]["name"] == "learner-view"}
        assert learner_bindings == {ns: [user] for ns, user in expected_owners.items()}
        assert [o["metadata"]["namespace"] for o in objects
                if o["kind"] == "Secret" and o["metadata"]["name"] == "adnr-maas"] == [f"adnr-demo-{user}" for user in seats]
        for username in seats:
            ns = f"adnr-demo-{username}"
            count = check_seat(objects, ns, model_namespace, "adnr-maas", temp, charts, fixture["litemaas"]["apiKey"],
                               dashboards[ns])
            assert count <= SEAT_OBJECT_BUDGET, f"{ns}: {count} child objects exceed the per-seat budget {SEAT_OBJECT_BUDGET}"
            print(f"{ns}: {count} child resources")
    check_seat_matrix(fixture, temp)
    print("Single-seat and two-seat Shared FSC renders passed against the local hub/edge charts.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="adnr-fsc-") as folder:
        main(Path(folder))
