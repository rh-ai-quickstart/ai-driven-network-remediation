"""Cluster-free invariants for rendered Shared RHDP FSC objects.

Each check takes plain Kubernetes objects (dicts) and raises AssertionError with
a message naming the offender. They work on `helm template` output (tier 1, see
verify-rhdp.py) and are meant to take a `kubectl get -o yaml` dump from Kind
unchanged (tier 2), so one contract covers both.
"""
import re
import subprocess

HOOK = "argocd.argoproj.io/hook"
WAVE = "argocd.argoproj.io/sync-wave"
WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet", "Job"}
PHASES = {"PreSync": 0, "Sync": 1, "PostSync": 2}
DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def ident(obj):
    meta = obj["metadata"]
    return obj["kind"], meta.get("namespace"), meta["name"]


def pod_spec(obj):
    return obj["spec"]["template"]["spec"]


def phase(obj):
    """The Argo CD phase an object syncs in (Helm hooks map onto Argo phases)."""
    notes = obj["metadata"].get("annotations", {})
    if HOOK in notes:
        return notes[HOOK].split(",")[0].strip()
    helm = notes.get("helm.sh/hook", "")
    if "pre-install" in helm or "pre-upgrade" in helm:
        return "PreSync"
    if "post-install" in helm or "post-upgrade" in helm:
        return "PostSync"
    return "Sync"


def wave(obj):
    notes = obj["metadata"].get("annotations", {})
    return int(notes.get(WAVE, notes.get("helm.sh/hook-weight", 0)))


def unique_resources(objects):
    """Argo CD halts a sync on RepeatedResourceWarning (#244)."""
    seen = set()
    for obj in objects:
        assert ident(obj) not in seen, f"resource rendered twice: {ident(obj)}"
        seen.add(ident(obj))


def resolve_references(objects, external=frozenset()):
    """Every Secret/ConfigMap/PVC/ServiceAccount a pod needs is rendered, or declared external."""
    have = {ident(o) for o in objects}
    for obj in objects:
        if obj["kind"] not in WORKLOADS:
            continue
        ns, spec = obj["metadata"]["namespace"], pod_spec(obj)
        who = ident(obj)

        def need(kind, name, optional=False):
            if optional or (kind, name) in external or (kind, ns, name) in have:
                return
            raise AssertionError(f"{who} needs {kind}/{name} which is not rendered")

        sa = spec.get("serviceAccountName")
        if sa and sa != "default":
            need("ServiceAccount", sa)
        for container in spec.get("containers", []) + spec.get("initContainers", []):
            for env in container.get("env", []):
                ref = env.get("valueFrom", {})
                if "secretKeyRef" in ref:
                    need("Secret", ref["secretKeyRef"]["name"], ref["secretKeyRef"].get("optional"))
                if "configMapKeyRef" in ref:
                    need("ConfigMap", ref["configMapKeyRef"]["name"], ref["configMapKeyRef"].get("optional"))
            for source in container.get("envFrom", []):
                if "secretRef" in source:
                    need("Secret", source["secretRef"]["name"], source["secretRef"].get("optional"))
                if "configMapRef" in source:
                    need("ConfigMap", source["configMapRef"]["name"], source["configMapRef"].get("optional"))
        for volume in spec.get("volumes", []):
            if "secret" in volume:
                need("Secret", volume["secret"]["secretName"], volume["secret"].get("optional"))
            if "configMap" in volume:
                need("ConfigMap", volume["configMap"]["name"], volume["configMap"].get("optional"))
            if "persistentVolumeClaim" in volume:
                need("PersistentVolumeClaim", volume["persistentVolumeClaim"]["claimName"])


def selectors_match(objects):
    """Each Service selects at least one pod template in its namespace (#244 selector mismatch)."""
    pods = [(o["metadata"]["namespace"], pod_spec_labels(o)) for o in objects if o["kind"] in WORKLOADS - {"Job"}]
    for svc in objects:
        selector = svc["kind"] == "Service" and svc["spec"].get("selector")
        if not selector:
            continue
        ns = svc["metadata"]["namespace"]
        assert any(n == ns and selector.items() <= labels.items() for n, labels in pods), \
            f"{ident(svc)} selects {selector} but no pod in {ns} carries those labels"


def pod_spec_labels(obj):
    return obj["spec"]["template"]["metadata"].get("labels", {})


def shell_scripts_parse(objects):
    """Rendered `bash -c`/`sh -c` scripts are syntactically valid (bash -n)."""
    for obj in objects:
        if obj["kind"] not in WORKLOADS:
            continue
        spec = pod_spec(obj)
        for container in spec.get("containers", []) + spec.get("initContainers", []):
            argv = list(container.get("command", [])) + list(container.get("args", []))
            for i, word in enumerate(argv[:-1]):
                if word.rsplit("/", 1)[-1] in ("bash", "sh") and argv[i + 1] == "-c" and i + 2 < len(argv):
                    check = subprocess.run(["bash", "-n"], input=argv[i + 2], text=True, capture_output=True)
                    assert check.returncode == 0, f"{ident(obj)}/{container['name']} script: {check.stderr.strip()}"


def valid_names(objects):
    """Namespaces and Services are DNS-1123 labels (<= 63 chars); long seat prefixes overflow."""
    for obj in objects:
        if obj["kind"] in ("Namespace", "Service"):
            name = obj["metadata"]["name"]
            assert len(name) <= 63 and DNS_LABEL.match(name), f"invalid DNS label {obj['kind']}/{name}"


def hook_needs(objects, consumer_suffix, producer_suffix):
    """A hook that waits on data written by another hook must run no earlier than it (#242).

    The producer lives in a child Application (Helm hook inside the hub chart), the
    consumer in the parent. The parent only reaches PostSync after every child
    Application is Healthy, i.e. after the child's own hooks finished.
    """
    jobs = [o for o in objects if o["kind"] == "Job"]
    consumers = [o for o in jobs if o["metadata"]["name"].endswith(consumer_suffix)]
    producers = [o for o in jobs if o["metadata"]["name"].endswith(producer_suffix)]
    assert consumers and producers, f"expected jobs *{consumer_suffix} and *{producer_suffix}"
    for consumer in consumers:
        assert PHASES[phase(consumer)] == PHASES["PostSync"], \
            f"{ident(consumer)} waits on {producer_suffix} but runs in {phase(consumer)}; it would deadlock the Sync phase"
        for producer in producers:
            assert phase(producer) == "PostSync" and wave(consumer) > wave(producer), \
                f"{ident(consumer)} (wave {wave(consumer)}) must run after {ident(producer)} (wave {wave(producer)})"


def check_seat_objects(objects, external=frozenset()):
    unique_resources(objects)
    resolve_references(objects, external)
    selectors_match(objects)
    shell_scripts_parse(objects)
    valid_names(objects)


def seat_namespaces(objects):
    """Hub namespaces of the seats in a dump: the ones that carry the Gitea StatefulSet."""
    return sorted(ns for kind, ns, name in map(ident, objects) if kind == "StatefulSet" and name == "gitea")


def check_cluster(objects):
    """Tier 2: the same object contract on what Argo CD really applied (kubectl get -o yaml).

    Hook Jobs are deleted after they succeed, so ordering (hook_needs) is not re-checked
    here; Argo CD actually executing the hooks is that proof.
    """
    seats = seat_namespaces(objects)
    assert seats, "no seat namespace (gitea StatefulSet) found in the dump"
    for ns in seats:
        check_seat_objects([o for o in objects if o["metadata"].get("namespace") in (ns, ns + "-edge")])
    return seats
