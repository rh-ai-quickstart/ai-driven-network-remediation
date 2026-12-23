"""Run every offline RHDP suite and report all failures, not just the first.

    make rhdp-contract-tests            # what CI runs
    python3 deploy/rhdp/tests/run.py    # same thing

Uses `uv run --script` when uv is installed (it provides PyYAML and ansible-core);
otherwise falls back to python3, where test_playbooks needs ansible-playbook on PATH.
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[2]
FIXTURE = "deploy/rhdp/pilot.example.yaml"
UV = shutil.which("uv")


def script(path, *args):
    rel = (TESTS / path).relative_to(ROOT).as_posix()
    return [*(["uv", "run", "--script"] if UV else [sys.executable]), rel, *args]


def plain(path, *args):
    return [sys.executable, (TESTS / path).relative_to(ROOT).as_posix(), *args]


SUITES = [
    ("helm lint", ["helm", "lint", "deploy/rhdp", "-f", FIXTURE]),
    ("unit: enable-ai hook", plain("unit/test_enable_ai.py", "-q")),
    ("unit: dashboard OAuth provisioner", plain("unit/test_dashboard_oauth.py", "-q")),
    ("unit: AAP provisioner", plain("unit/test_aap.py", "-q")),
    ("unit: invariants + fork guard", plain("unit/test_invariants.py", "-q")),
    ("unit: playbooks", script("unit/test_playbooks.py", "-q")),
    ("contract: Shared FSC renders", script("contract/verify_rhdp.py")),
    ("unit: Showroom guide", script("unit/test_showroom.py", "-q")),
]


def main():
    results = []
    for name, command in SUITES:
        print(f"\n=== {name}\n$ {' '.join(command)}", flush=True)
        started = time.time()
        code = subprocess.run(command, cwd=ROOT).returncode
        results.append((name, code, time.time() - started))
    print("\n=== RHDP offline suites")
    for name, code, seconds in results:
        print(f"{'PASS' if code == 0 else 'FAIL'}  {seconds:6.1f}s  {name}")
    failed = [name for name, code, _ in results if code]
    if failed:
        sys.exit(f"{len(failed)} suite(s) failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
