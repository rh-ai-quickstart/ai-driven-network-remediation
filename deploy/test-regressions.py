# /// script
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Red-green proof that the RHDP contract tests catch the bugs we already fixed.

For each fix commit below this script checks out HEAD in a scratch git worktree,
reverse-applies the commit's deploy/rhdp changes (the bug comes back) and runs
`make rhdp-contract-tests` there. That gate must FAIL (red) with the expected
signature. `make rhdp-contract-tests` on the real tree is the green half, so a
regression that slips past the contract tests turns this suite red.

Needs full git history (actions/checkout fetch-depth: 0) and network for helm.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (fix commit, bug, text the red run must show so it is red for the right reason)
REGRESSIONS = [
    ("e15b146", "#242 seats from user.count / AAP provision as PostSync", '"PostSync"'),
    ("ddc71ad", "#243 custom seat prefixes and workshop order validation", "Expected the FSC numbered user list"),
    ("055c437", "#244 duplicate llamastack-service Deployment (2nd hub source)", "must be a single source"),
    ("2649bcd", "#244 llama-stack apiToken ${env.X} bad substitution", "bad substitution"),
    ("d007200", "multi-seat orders must reuse the order MaaS key", "Multiple learners need a separately provisioned"),
    ("b580044", "AAP execution environment names must be seat scoped", "test_execution_environment_name_is_seat_scoped"),
]


def git(*args, **kw):
    return subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, **kw)


def replay(commit, scratch):
    """Return the CI gate result for a checkout of HEAD with `commit`'s deploy/rhdp fix undone."""
    added = git("worktree", "add", "--detach", str(scratch), "HEAD")
    assert added.returncode == 0, added.stderr
    try:
        patch = git("diff", f"{commit}^", commit, "--", "deploy/rhdp")
        assert patch.returncode == 0 and patch.stdout, f"{commit} has no deploy/rhdp change"
        undo = subprocess.run(["git", "apply", "-R", "-"], cwd=scratch, input=patch.stdout,
                              text=True, capture_output=True)
        if undo.returncode:
            # Later fixes touched the same lines: restore the files as they were before.
            for path in git("diff", "--name-only", f"{commit}^", commit, "--", "deploy/rhdp").stdout.split():
                old = git("show", f"{commit}^:{path}")
                target = scratch / path
                if old.returncode:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(old.stdout)
        # The exact gate CI runs, executed inside the broken checkout.
        return subprocess.run(["make", "rhdp-contract-tests"], cwd=scratch, text=True, capture_output=True)
    finally:
        git("worktree", "remove", "--force", str(scratch))


def main():
    caught, missed = [], []
    for commit, bug, signature in REGRESSIONS:
        if git("cat-file", "-e", commit).returncode:
            sys.exit(f"{commit} is not in this checkout; fetch full history (fetch-depth: 0)")
        with tempfile.TemporaryDirectory(prefix="adnr-red-") as folder:
            result = replay(commit, Path(folder) / "tree")
        output = result.stdout + result.stderr
        lines = [l.strip() for l in output.splitlines() if re.search(r"AssertionError|FAIL:|Error:|bad substitution", l)]
        asserts = [l.strip() for l in output.splitlines() if l.startswith("    assert ")]
        reason = (lines or ["no failure message"])[-1]
        if reason == "AssertionError" and asserts:
            reason = "failed check: " + asserts[-1]
        red = result.returncode != 0 and signature in output
        print(f"{'RED (caught)' if red else 'GREEN (MISSED)':15} {commit} {bug}\n{'':15} -> {reason[:150]}", flush=True)
        if os.environ.get("VERBOSE"):
            print("\n".join("    | " + l for l in lines[-6:]))
        (caught if red else missed).append(commit)
    print(f"\n{len(caught)}/{len(REGRESSIONS)} historical bugs are caught by the contract tests")
    if missed:
        sys.exit(f"contract tests did NOT catch: {', '.join(missed)}")


if __name__ == "__main__":
    main()
