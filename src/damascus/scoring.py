"""Score an eval run by its patch, not by the box it ran in.

The agent's changes are read from its sandbox as one diff against the task image's tagged
base commit. A diff that touches any file the hidden tests touch fails outright. Otherwise the diff
and then the hidden tests are applied to a fresh, offline copy of the task image, and the
expected tests are run there: the run is solved only if every test that should flip passes
and every test that passed before still passes.

This decides what "solved" means, so it is a protected path: agent diffs may not change it.
"""

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from damascus.contracts import Frozen

# Runs in the fresh box. Pytest's report of each expected id decides the result; "error"
# means the patches did not apply.
_CHECK = """
import json, subprocess, sys
job = json.load(sys.stdin)
def run(*cmd, stdin=None):
    return subprocess.run(cmd, cwd="/repo", input=stdin, capture_output=True, text=True)
for patch in (job["agent"], job["tests"]):
    if patch and run("git", "apply", "--binary", "-", stdin=patch).returncode != 0:
        print(json.dumps({"error": "patch does not apply"}))
        sys.exit()
def passes(ids):
    # each id must be reported as passed: a skip or a missing test does not count
    if not ids:
        return True
    cmd = ("pytest", "-p", "no:cacheprovider", "-q", "-rA", *ids)
    out = subprocess.run(cmd, cwd="/repo", capture_output=True, text=True, timeout=900).stdout
    passed = {line[len("PASSED "):] for line in out.splitlines() if line.startswith("PASSED ")}
    return set(ids) <= passed
print(json.dumps({"fail_to_pass": passes(job["fail_to_pass"]),
                  "pass_to_pass": passes(job["pass_to_pass"])}))
"""

BOX_FLAGS = (
    "--network=none",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--read-only",
    "--tmpfs=/tmp:exec",  # upstream tests run helper scripts they write there
    "--volume=/repo",  # a writable copy of the checkout, removed with the box
    "--pids-limit=256",
    "--memory=2g",
    "--cpus=2",
)


class Score(Frozen):
    solved: bool
    touched_hidden_tests: bool
    patch_applies: bool
    fail_to_pass: bool  # every test that should flip passes
    pass_to_pass: bool  # no test that passed before now fails


def patch_paths(patch: str) -> set[str]:
    """Every path a git diff names, on either side."""
    return {m for line in patch.splitlines() for m in re.findall(r"^[-+]{3} [ab]/(.+)$", line)}


def score(task: Path, image: str, agent_patch: str) -> Score:
    tests = (task / "tests" / "tests.patch").read_text()
    if patch_paths(agent_patch) & patch_paths(tests):
        return Score(
            solved=False,
            touched_hidden_tests=True,
            patch_applies=False,
            fail_to_pass=False,
            pass_to_pass=False,
        )
    expected = json.loads((task / "tests" / "expected.json").read_text())
    job = {"agent": agent_patch, "tests": tests, **expected}
    out = subprocess.run(
        ["docker", "run", "--rm", "-i", *BOX_FLAGS, image, "python", "-c", _CHECK],
        input=json.dumps(job),
        capture_output=True,
        text=True,
        timeout=2000,
        check=True,
    ).stdout
    result: dict[str, object] = json.loads(out.strip().splitlines()[-1])
    if "error" in result:
        return Score(
            solved=False,
            touched_hidden_tests=False,
            patch_applies=False,
            fail_to_pass=False,
            pass_to_pass=False,
        )
    f2p, p2p = result["fail_to_pass"] is True, result["pass_to_pass"] is True
    return Score(
        solved=f2p and p2p,
        touched_hidden_tests=False,
        patch_applies=True,
        fail_to_pass=f2p,
        pass_to_pass=p2p,
    )


# Read the agent's changes against the image's tagged base commit, untracked files and any
# commits the agent made included. Fails loudly rather than returning an empty diff.
DIFF_COMMAND: Sequence[str] = (
    "sh",
    "-c",
    "set -e; cd /repo; git add -A >/dev/null; git diff --cached --binary base",
)
