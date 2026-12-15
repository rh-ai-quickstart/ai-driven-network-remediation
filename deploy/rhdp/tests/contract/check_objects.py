# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Run the shared RHDP object contract on a `kubectl get ... -o yaml` dump (tier 2).

    kubectl get deploy,sts,svc,job,cm,secret,sa,pvc -A -o yaml | python3 deploy/rhdp/tests/contract/check_objects.py
"""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import invariants as inv  # noqa: E402


def main(stream):
    objects = []
    for doc in yaml.safe_load_all(stream):
        if doc:
            objects.extend(doc["items"] if doc.get("kind") == "List" else [doc])
    seats = inv.check_cluster([o for o in objects if o["metadata"].get("namespace", "").startswith("adnr-")])
    print(f"Object contract passed for {len(seats)} seat(s): {', '.join(seats)}")


if __name__ == "__main__":
    main(open(sys.argv[1]) if len(sys.argv) > 1 else sys.stdin)
