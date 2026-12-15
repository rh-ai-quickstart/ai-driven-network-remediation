# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Emit permissive stub CRDs for every non-built-in kind in rendered manifests (stdin).

Kind has no OpenShift, AAP or OpenShift AI, but Argo CD only needs the resource types
to exist to compare and apply objects. Extra kinds can be passed as group/version/Kind.
"""
import sys

import yaml

BUILTIN = {"", "apps", "batch", "autoscaling", "policy", "networking.k8s.io", "rbac.authorization.k8s.io",
           "storage.k8s.io", "apiextensions.k8s.io", "argoproj.io", "admissionregistration.k8s.io"}
CLUSTER_SCOPED = {"ConsoleLink", "ConsoleYAMLSample"}


def plural(kind):
    word = kind.lower()
    return word[:-1] + "ies" if word.endswith("y") else word + ("es" if word.endswith(("s", "x")) else "s")


def main(stream, extra):
    kinds = {tuple(g.split("/")) for g in extra}
    for doc in yaml.safe_load_all(stream):
        if doc and "/" in doc.get("apiVersion", ""):
            group, version = doc["apiVersion"].split("/")
            if group not in BUILTIN and not group.endswith(".k8s.io"):
                kinds.add((group, version, doc["kind"]))
    for group, version, kind in sorted(kinds):
        print("---")
        print(yaml.safe_dump({
            "apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
            "metadata": {"name": f"{plural(kind)}.{group}"},
            "spec": {"group": group, "scope": "Cluster" if kind in CLUSTER_SCOPED else "Namespaced",
                     "names": {"kind": kind, "plural": plural(kind), "singular": kind.lower()},
                     "versions": [{"name": version, "served": True, "storage": True, "schema": {
                         "openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]},
        }))


if __name__ == "__main__":
    main(sys.stdin, sys.argv[1:])
