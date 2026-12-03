"""Check that edge RBAC teardown only removes this installation's cluster RBAC."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make not available")

# Stands in for `oc`, backed by a JSON file of cluster-scoped objects.
FAKE_OC = """\
import json, os, re, sys

path = os.environ["FAKE_CLUSTER"]
with open(path) as handle:
    state = json.load(handle)
args = sys.argv[1:]

def remove(kind, name):
    state.get(kind, {}).pop(name, None)

if os.environ.get("FAKE_OC_FAIL") and args[:1] == ["get"]:
    sys.exit("error: You must be logged in to the server")
if args[:1] == ["get"] and args[1] in ("clusterrole", "clusterrolebinding"):
    kind, name = args[1], args[2]
    obj = state[kind].get(name)
    if obj is not None:
        output = args[args.index("-o") + 1]
        if output == "name":
            print(f"{kind}/{name}")
        elif "roleRef" in output:
            print(obj["role"], end="")
        else:
            for subject in obj["subjects"]:
                print(f"{subject[0]}:{subject[1]}")
elif args[:1] == ["delete"] and "-f" in args:
    for doc in re.split(r"^---$", sys.stdin.read(), flags=re.M):
        kind = re.search(r"^kind: (ClusterRole|ClusterRoleBinding)$", doc, flags=re.M)
        if kind:
            remove(kind[1].lower(), re.search(r"^  name: (\\S+)", doc, flags=re.M)[1])
elif args[:1] == ["delete"] and args[1] in ("clusterrole", "clusterrolebinding"):
    remove(args[1], args[2])

with open(path, "w") as handle:
    json.dump(state, handle)
"""


def installation(namespace, edge_namespace):
    """Cluster-scoped RBAC the edge setup creates for one installation."""
    return {
        f"hub-edge-rbac-{namespace}": namespace,
        f"noc-openshift-mcp-{edge_namespace}": edge_namespace,
    }


def cluster(owners):
    return {
        "clusterrole": {name: {} for name in owners},
        "clusterrolebinding": {
            name: {"role": name, "subjects": [["ServiceAccount", owner]]} for name, owner in owners.items()
        },
    }


def teardown(tmp_path, state, namespace, edge_namespace, make_args=(), **env):
    state_file = tmp_path / "cluster.json"
    state_file.write_text(json.dumps(state))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "oc"
    fake.write_text(f"#!{sys.executable}\n{FAKE_OC}")
    fake.chmod(0o755)
    result = subprocess.run(
        ["make", "edge-rbac-teardown", f"NAMESPACE={namespace}", f"EDGE_NAMESPACE={edge_namespace}", *make_args],
        cwd=REPO_ROOT,
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
             "FAKE_CLUSTER": str(state_file), **env},
        capture_output=True,
        text=True,
        check=False,
    )
    return result, json.loads(state_file.read_text())


def names(state):
    return {kind: sorted(objects) for kind, objects in state.items()}


@pytest.mark.parametrize("namespace, edge", [("hub", "dark-noc-edge"), ("team-a-hub", "team-a-edge")])
def test_removes_this_installations_cluster_rbac(tmp_path, namespace, edge):
    result, state = teardown(tmp_path, cluster(installation(namespace, edge)), namespace, edge)

    assert result.returncode == 0, result.stderr
    assert names(state) == {"clusterrole": [], "clusterrolebinding": []}


def test_keeps_another_installations_cluster_rbac(tmp_path):
    # The default "hub" install and a manually set up, unprefixed MCP account.
    others = {**installation("hub", "dark-noc-edge"), "noc-openshift-mcp": "someone-elses-edge"}
    owners = {**others, **installation("team-a-hub", "team-a-edge")}

    result, state = teardown(tmp_path, cluster(owners), "team-a-hub", "team-a-edge")

    assert result.returncode == 0, result.stderr
    assert names(state) == names(cluster(others))


def test_removes_manually_set_up_mcp_rbac_it_owns(tmp_path):
    owners = {"noc-openshift-mcp": "team-a-edge"}

    result, state = teardown(tmp_path, cluster(owners), "team-a-hub", "team-a-edge")

    assert result.returncode == 0, result.stderr
    assert names(state) == {"clusterrole": [], "clusterrolebinding": []}


def test_keeps_a_binding_shared_with_another_namespace(tmp_path):
    state = cluster({"noc-openshift-mcp": "team-a-edge"})
    state["clusterrolebinding"]["noc-openshift-mcp"]["subjects"].append(["ServiceAccount", "other-edge"])

    result, after = teardown(tmp_path, state, "team-a-hub", "team-a-edge")

    assert result.returncode == 0, result.stderr
    assert names(after) == names(state)
    assert "SKIP" in result.stdout


def test_keeps_a_cluster_role_with_no_binding_to_prove_ownership(tmp_path):
    state = {"clusterrole": {"noc-openshift-mcp": {}}, "clusterrolebinding": {}}

    result, after = teardown(tmp_path, state, "team-a-hub", "team-a-edge")

    assert result.returncode == 0, result.stderr
    assert names(after) == names(state)
    assert "SKIP" in result.stdout


def test_fails_when_ownership_cannot_be_checked(tmp_path):
    state = cluster(installation("team-a-hub", "team-a-edge"))

    result, after = teardown(tmp_path, state, "team-a-hub", "team-a-edge", FAKE_OC_FAIL="1")

    assert result.returncode != 0
    assert names(after) == names(state)


def test_teardown_uses_custom_fullname_hook_names(tmp_path):
    # fullnameOverride=demo yields demo-edge-rbac-<namespace>, not hub-edge-rbac-*.
    namespace, edge = "team-a-hub", "team-a-edge"
    custom = f"demo-edge-rbac-{namespace}"
    owners = {
        custom: namespace,
        f"hub-edge-rbac-{namespace}": namespace,
        f"noc-openshift-mcp-{edge}": edge,
    }

    result, state = teardown(
        tmp_path,
        cluster(owners),
        namespace,
        edge,
        make_args=[f"EDGE_RBAC_HOOK_NAMES={custom}"],
    )

    assert result.returncode == 0, result.stderr
    assert names(state) == names(
        cluster({f"hub-edge-rbac-{namespace}": namespace})
    )


def test_hook_name_script_reads_custom_fullname_from_helm(tmp_path):
    fake_helm = tmp_path / "helm"
    fake_helm.write_text(
        f"""\
#!{sys.executable}
import sys
if sys.argv[1] == "status":
    raise SystemExit(0)
if sys.argv[1:3] == ["get", "hooks"]:
    print('''---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: demo-edge-rbac-team-a-hub
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: demo-edge-rbac-team-a-hub
''')
    raise SystemExit(0)
raise SystemExit(f"unexpected helm args: {{sys.argv!r}}")
"""
    )
    fake_helm.chmod(0o755)

    result = subprocess.run(
        ["bash", "scripts/edge-rbac-hook-names.sh", "hub", "team-a-hub"],
        cwd=REPO_ROOT,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "demo-edge-rbac-team-a-hub"
