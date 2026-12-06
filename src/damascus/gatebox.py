"""The gate box: apply a patch to a fresh checkout and say whether the repository's own tests accept it.

Runs in a box with no network, from the repository image. It reads one JSON request on stdin
(`base_commit`, `patch`, `test_patch`, `acceptance_tests`) and answers with its exit status, which
code the agent wrote cannot change from a child process the way it could a line of output:

    0   the tests accept the patch
    10  they do not
    else  the check could not be made (a crash, a timeout)

The tests that run are the ones in the base commit. A test patch may add new files under tests/;
a patch that changes or deletes an existing file fails, so the agent cannot weaken a test, and
the protected tests always run as they were at the base. The patch is accepted only if every test
the image's own run passed still passes, and every acceptance test named in the ticket passes.

Standard library only, so it runs from the agent environment without the repository's packages.

    python -P -m damascus.gatebox < request.json
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SOURCE = Path("/repo")  # the image's checkout, on a read-only root
WORK = Path("/work/repo")
BASELINE = Path("/opt/baseline/pytest.txt")  # what the suite passed when the image was built
PYTEST = ("pytest",)
SUITE_SECONDS = 1800

ACCEPTED = 0
REJECTED = 10

_PASSED = re.compile(r"^PASSED (.+)$", re.MULTILINE)  # ids can hold spaces
_FAILED = re.compile(r"^(?:FAILED|ERROR) (.+)$", re.MULTILINE)


def git(repo: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    # --no-replace-objects: a replace ref in the checkout must not change what is applied
    return subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def applies(repo: Path, patch: str) -> bool:
    return git(repo, "apply", "--binary", "-", stdin=patch).returncode == 0


def only_adds_tests(repo: Path) -> bool:
    """True if the working tree holds nothing but new files under tests/."""
    listing = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    entries = [entry for entry in listing.split("\0") if entry]
    return all(e[:2] == "??" and e[3:].startswith("tests/") for e in entries)


def accepted(entry: str, passed: set[str], failed: set[str]) -> bool:
    """An acceptance test, or a whole file of them, has passed and nothing under it has not."""
    under = (f"{entry}::", f"{entry}[")

    def mine(ids: set[str]) -> set[str]:
        return {i for i in ids if i == entry or i.startswith(under)}

    return bool(mine(passed)) and not mine(failed)


def decide(
    request: dict[str, Any],
    source: Path = SOURCE,
    work: Path = WORK,
    baseline: Path = BASELINE,
    seconds: float = SUITE_SECONDS,
) -> bool:
    shutil.copytree(source, work, symlinks=True)
    head = git(work, "rev-parse", "HEAD").stdout.strip()
    if head != request["base_commit"]:
        raise RuntimeError(f"the image holds {head}, not {request['base_commit']}")
    test_patch, patch = request["test_patch"], request["patch"]
    if test_patch and not (applies(work, test_patch) and only_adds_tests(work)):
        return False
    if patch and not applies(work, patch):
        return False
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if (work / "src").is_dir():
        env["PYTHONPATH"] = str(work / "src")
    done = subprocess.run(
        [*PYTEST, "-p", "no:cacheprovider", "-q", "-rA"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=seconds,
    )
    passed = set(_PASSED.findall(done.stdout))
    failed = {line.split(" - ")[0] for line in _FAILED.findall(done.stdout)}
    before = set(_PASSED.findall(baseline.read_text()))
    wanted: list[str] = request["acceptance_tests"]
    return before <= passed and all(accepted(entry, passed, failed) for entry in wanted)


def main() -> int:
    return ACCEPTED if decide(json.load(sys.stdin)) else REJECTED


if __name__ == "__main__":
    sys.exit(main())
