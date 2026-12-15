# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Assert Argo CD generated and compared every seat Application cleanly (tier 2).

    kubectl get applications.argoproj.io -n openshift-gitops -o json | python3 deploy/rhdp/tests/kind/check_argo_apps.py

Argo CD reports problems it only finds while comparing live state with rendered
manifests as Application conditions. RepeatedResourceWarning (#244) is one: the
sync halts with half the stack Missing, and no offline render can show it.
"""
import json
import sys

import yaml

FATAL = ("RepeatedResourceWarning", "ComparisonError", "InvalidSpecError", "UnknownError",
         "SharedResourceWarning", "SyncError")


def check(items, expect):
    assert len(items) >= expect, f"expected at least {expect} Applications, found {len(items)}"
    problems = []
    for app in items:
        name = app["metadata"]["name"]
        status = app.get("status", {})
        if not status.get("sync", {}).get("revision") and not status.get("sync", {}).get("revisions"):
            problems.append(f"{name}: manifests were never generated (no revision resolved)")
        for cond in status.get("conditions", []):
            if cond["type"] in FATAL:
                problems.append(f"{name}: {cond['type']}: {cond.get('message', '')[:300]}")
    assert not problems, "Argo CD reports problems:\n  " + "\n  ".join(problems)
    return len(items)


def main(stream, expect):
    data = json.load(stream)
    items = data["items"] if data.get("kind") == "List" else [data]
    print(f"{check(items, expect)} Applications compared cleanly by Argo CD")


if __name__ == "__main__":
    main(sys.stdin, int(sys.argv[1]) if len(sys.argv) > 1 else 1)
