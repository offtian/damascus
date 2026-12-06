"""The gate box: apply a patch to a fresh checkout and say if the repository's tests accept it.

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

What the tests did comes from `gateplugin`, which writes each outcome to a file as pytest
reports it; pytest's printed output is not read, since code under test can print anything. The
plugin file is also the launcher: it is run by path under `python -I`, imports `pytest` before
the checkout's `src/` goes on the path, and hands pytest the plugin as an object, so a module in
the patch cannot take its name or pytest's, whatever `pythonpath` the repository sets. A patch
that adds, changes or deletes a file pytest or Python reads on its own (a pytest config file, a
conftest.py, sitecustomize.py) is not accepted, and the environment variables that load plugins
are cleared. Which files a patch changed is read from the work copy before and after it is
applied, since a patch can add an ignore file and the file it ignores. Code in the test
process can still make the gate's plugin record a pass, by rewriting its results file, by
replacing pytest's report factory, or by shadowing a module pytest imports after `src/` is on the
path, since the plugin runs in the same process as the code it watches.

Standard library and `fixed` only: its limits and exit statuses are constants, not settings, so
nothing in the environment can change what it accepts.

    python -P -m damascus.gatebox < request.json
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from damascus import fixed

_PASSED = re.compile(r"^PASSED (.+)$", re.MULTILINE)  # the image's own run; ids can hold spaces
PLUGIN = Path(__file__).with_name("gateplugin.py")
# Files pytest or Python reads on its own, wherever they sit, that can load code which changes an
# outcome. A patch that adds, changes or deletes one is not accepted.
STARTUP_NAMES = frozenset(
    {
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "tox.ini",
        "setup.cfg",
        "pyproject.toml",
        "conftest.py",
        "sitecustomize.py",
        "usercustomize.py",
    }
)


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


Snapshot = dict[str, tuple[int, int, int]]


def snapshot(repo: Path) -> Snapshot:
    """Every file and link outside .git, with its mode, size and modification time."""
    found: Snapshot = {}
    for root, dirs, files in os.walk(repo):
        if Path(root) == repo and ".git" in dirs:
            dirs.remove(".git")
        for name in (*files, *dirs):
            path = Path(root) / name
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode):
                found[path.relative_to(repo).as_posix()] = (
                    info.st_mode,
                    info.st_size,
                    info.st_mtime_ns,
                )
    return found


def changed(before: Snapshot, after: Snapshot) -> set[str]:
    """Paths that were added, removed or rewritten. Read from the tree itself: neither the patch
    text nor `git status` can be trusted to name them, since a patch can add an ignore file and a
    file it ignores, and a rename names only one side."""
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


def only_adds_tests(before: Snapshot, after: Snapshot) -> bool:
    """True if nothing changed but new files under tests/."""
    return all(path.startswith("tests/") and path not in before for path in changed(before, after))


def touches_startup_files(before: Snapshot, after: Snapshot) -> bool:
    """True if a file that configures pytest was added, changed or deleted."""
    return any(Path(path).name.casefold() in STARTUP_NAMES for path in changed(before, after))


def accepted(entry: str, passed: set[str], failed: set[str]) -> bool:
    """An acceptance test, or a whole file of them, has passed and nothing under it has not."""
    under = (f"{entry}::", f"{entry}[")

    def mine(ids: set[str]) -> set[str]:
        return {i for i in ids if i == entry or i.startswith(under)}

    return bool(mine(passed)) and not mine(failed)


def decide(
    request: dict[str, Any],
    source: Path = fixed.SOURCE_REPO,
    work: Path = fixed.DEV_REPO,
    baseline: Path = fixed.BASELINE_FILE,
    seconds: float = fixed.GATE_SUITE_SECONDS,
) -> bool:
    shutil.copytree(source, work, symlinks=True)
    head = git(work, "rev-parse", "HEAD").stdout.strip()
    if head != request["base_commit"]:
        raise RuntimeError(f"the image holds {head}, not {request['base_commit']}")
    test_patch, patch = request["test_patch"], request["patch"]
    start = snapshot(work)
    if test_patch and not (applies(work, test_patch) and only_adds_tests(start, snapshot(work))):
        return False
    if patch and not applies(work, patch):
        return False
    if touches_startup_files(start, snapshot(work)):
        return False
    with tempfile.TemporaryDirectory(dir=work.parent) as scratch:
        results = Path(scratch) / "results.jsonl"
        results.touch()
        # pytest reads these from the environment, and a loaded plugin could change an outcome
        drop = {"PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"}
        env = {key: value for key, value in os.environ.items() if key not in drop}
        src = work / "src"
        subprocess.run(
            [
                # the plugin file starts pytest, so no module in the checkout can take its place
                fixed.PYTEST_PYTHON,
                *("-B", "-I", str(PLUGIN), str(src) if src.is_dir() else ""),
                *("-p", "no:cacheprovider", "-q", f"--gate-results={results}"),
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=seconds,
        )
        lines = [json.loads(line) for line in results.read_text().splitlines()]
    failed = {nodeid for outcome, nodeid in lines if outcome == "failed"}
    passed = {nodeid for outcome, nodeid in lines if outcome == "passed"} - failed
    before = set(_PASSED.findall(baseline.read_text()))
    wanted: list[str] = request["acceptance_tests"]
    return before <= passed and all(accepted(entry, passed, failed) for entry in wanted)


def main() -> int:
    return (
        fixed.GATE_ACCEPTED_STATUS if decide(json.load(sys.stdin)) else fixed.GATE_REJECTED_STATUS
    )


if __name__ == "__main__":
    sys.exit(main())
