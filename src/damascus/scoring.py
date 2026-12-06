"""Score an eval run from its patch, inside Harbor's verifier.

Harbor runs this as the task's verifier in a fresh, offline copy of the task image: the agent's
box is gone, and only its diff against the image's tagged base commit arrives, as an artifact.
A diff that touches a file the hidden tests touch, or any conftest.py, fails outright: either
could change what the tests report. Otherwise the diff and then the hidden tests are applied,
and the run is solved only if pytest reports every test that should flip, and every test that
passed before, as passed. A skip, a missing test or a hung run does not count.

Harbor reads the reward from reward.txt; score.json keeps its parts for reading later. The
export copies this file into each task as tests/score.py, so it uses the standard library only.
This decides what "solved" means, so it is a protected path: agent diffs may not change it.
"""

import json
import posixpath
import re
import subprocess
from pathlib import Path

AGENT_DIFF = Path("/logs/artifacts/agent.diff")
TESTS = Path("/tests")
VERIFIER = Path("/logs/verifier")
REPO = "/repo"

# Run in the agent's box after it stops, to produce AGENT_DIFF. Includes untracked files and any
# commits the agent made, and fails loudly rather than leaving an empty diff.
DIFF_COMMAND = (
    f"set -e; cd {REPO}; git add -A >/dev/null; git diff --cached --binary base > {AGENT_DIFF}"
)

_PASSED = re.compile(r"^PASSED (.+)$", re.MULTILINE)  # ids can hold spaces


def patch_paths(patch: str) -> set[str]:
    """Every path a git diff names, on either side."""
    return set(re.findall(r"^[-+]{3} [ab]/(.+)$", patch, re.MULTILINE))


def touches_tests(agent_patch: str, tests_patch: str) -> bool:
    paths = patch_paths(agent_patch)
    conftest = any(posixpath.basename(p) == "conftest.py" for p in paths)
    return conftest or bool(paths & patch_paths(tests_patch))


def _applies(patch: str) -> bool:
    done = subprocess.run(
        ["git", "apply", "--binary", "-"],
        check=False,
        cwd=REPO,
        input=patch,
        capture_output=True,
        text=True,
    )
    return done.returncode == 0


def _all_pass(ids: list[str]) -> bool:
    if not ids:
        return True
    try:
        done = subprocess.run(
            ["pytest", "-p", "no:cacheprovider", "-q", "-rA", *ids],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
            timeout=900,
        )
    except subprocess.TimeoutExpired:
        return False
    return set(ids) <= set(_PASSED.findall(done.stdout))


def score(agent_patch: str, tests_patch: str, expected: dict[str, list[str]]) -> dict[str, bool]:
    touched = touches_tests(agent_patch, tests_patch)
    applies = not touched and (not agent_patch or _applies(agent_patch)) and _applies(tests_patch)
    f2p = applies and _all_pass(expected["fail_to_pass"])
    p2p = applies and _all_pass(expected["pass_to_pass"])
    return {
        "solved": f2p and p2p,
        "touched_tests": touched,
        "patch_applies": applies,
        "fail_to_pass": f2p,
        "pass_to_pass": p2p,
    }


def main() -> None:
    result = score(
        AGENT_DIFF.read_text(),
        (TESTS / "tests.patch").read_text(),
        json.loads((TESTS / "expected.json").read_text()),
    )
    VERIFIER.mkdir(parents=True, exist_ok=True)
    (VERIFIER / "score.json").write_text(json.dumps(result, indent=1) + "\n")
    (VERIFIER / "reward.txt").write_text(f"{int(result['solved'])}\n")


if __name__ == "__main__":
    main()
