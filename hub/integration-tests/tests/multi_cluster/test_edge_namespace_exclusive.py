"""Reject a second hub install that reuses another hub's EDGE_NAMESPACE."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make not available")

FAKE_OC = """\
import json, os, sys

path = os.environ["FAKE_CLUSTER"]
with open(path) as handle:
    state = json.load(handle)
args = sys.argv[1:]

if args[:1] == ["get"] and args[1] == "serviceaccount":
    name, ns = args[2], args[args.index("-n") + 1]
    if name in state.get("serviceaccounts", {}).get(ns, {}):
        print(f"serviceaccount/{name}")
elif args[:1] == ["get"] and args[1] == "secret":
    name, ns = args[2], args[args.index("-n") + 1]
    if name in state.get("secrets", {}).get(ns, {}):
        print(f"secret/{name}")
"""


def run_check(tmp_path, state, edge_namespace, hub_namespace, **env):
    state_file = tmp_path / "cluster.json"
    state_file.write_text(json.dumps(state))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "oc"
    fake.write_text(f"#!{sys.executable}\n{FAKE_OC}")
    fake.chmod(0o755)
    # pr-unit-tests sets SKIP_OC_CHECK=1 for the multi-cluster job; clear it so
    # the exclusive-edge gate still runs against the fake oc.
    child_env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_CLUSTER": str(state_file),
        **env,
    }
    child_env.pop("SKIP_OC_CHECK", None)
    return subprocess.run(
        [
            "make",
            "_check-edge-namespace-exclusive",
            f"NAMESPACE={hub_namespace}",
            f"EDGE_NAMESPACE={edge_namespace}",
            "EDGE_RBAC_ENABLED=true",
            "CLUSTER_COUNT=1",
        ],
        cwd=REPO_ROOT,
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_allows_first_install_when_edge_is_empty(tmp_path):
    result = run_check(tmp_path, {"serviceaccounts": {}, "secrets": {}}, "dark-noc-edge", "hub-b")

    assert result.returncode == 0, result.stderr + result.stdout


def test_allows_reinstall_when_this_hub_already_has_kubeconfig(tmp_path):
    state = {
        "serviceaccounts": {"dark-noc-edge": {"noc-openshift-mcp": {}}},
        "secrets": {"hub-b": {"noc-openshift-edge-kubeconfig": {}}},
    }

    result = run_check(tmp_path, state, "dark-noc-edge", "hub-b")

    assert result.returncode == 0, result.stderr + result.stdout


def test_rejects_second_hub_reusing_default_edge_namespace(tmp_path):
    # hub-a already installed against the default EDGE_NAMESPACE; hub-b must not reuse it.
    state = {
        "serviceaccounts": {"dark-noc-edge": {"noc-openshift-mcp": {}}},
        "secrets": {"hub-a": {"noc-openshift-edge-kubeconfig": {}}},
    }

    result = run_check(tmp_path, state, "dark-noc-edge", "hub-b")

    assert result.returncode != 0
    assert "dedicated EDGE_NAMESPACE" in result.stdout + result.stderr
