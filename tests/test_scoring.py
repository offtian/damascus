import json
import shutil
import subprocess
from pathlib import Path

import pytest

from damascus.evalset import ROOT, SCORER_IMAGE, TASKS
from damascus.scoring import patch_paths, touches_tests

PATCH = """diff --git a/src/agents/x.py b/src/agents/x.py
--- a/src/agents/x.py
+++ b/src/agents/x.py
@@ -1 +1 @@
-a
+b
diff --git a/tests/test_new.py b/tests/test_new.py
new file mode 100644
--- /dev/null
+++ b/tests/test_new.py
@@ -0,0 +1 @@
+x
"""

SOURCE_ONLY = PATCH.split("diff --git a/tests")[0]


def test_patch_paths_reads_both_sides() -> None:
    assert patch_paths(PATCH) == {"src/agents/x.py", "tests/test_new.py"}


def test_touching_a_hidden_test_or_any_conftest_counts_as_touching_the_tests() -> None:
    assert touches_tests(PATCH, PATCH)
    assert touches_tests(SKIP_EVERYTHING, PATCH)
    assert not touches_tests(
        SOURCE_ONLY, "diff --git a/tests/y.py b/tests/y.py\n+++ b/tests/y.py\n"
    )


SKIP_EVERYTHING = """diff --git a/src/conftest.py b/src/conftest.py
new file mode 100644
--- /dev/null
+++ b/src/conftest.py
@@ -0,0 +1,6 @@
+import pytest
+
+
+def pytest_collection_modifyitems(items):
+    for item in items:
+        item.add_marker(pytest.mark.skip)
"""

TASK = TASKS / "openai-agents-python-6319"
IMAGE = "damascus-task:6319"


def _have_image() -> bool:
    if not (TASK / "tests" / "Dockerfile").exists() or shutil.which("docker") is None:
        return False
    found = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
    return found.returncode == 0


@pytest.fixture(scope="module")
def verifier() -> str:
    """The task's verifier image, built as Harbor builds it, with the scorer as it is now."""
    subprocess.run(
        ["docker", "build", "-q", "--target=scorer", f"--tag={SCORER_IMAGE}", str(ROOT)],
        capture_output=True,
        check=True,
    )
    image = "damascus-test-verifier"
    subprocess.run(
        ["docker", "build", "-q", f"--tag={image}", str(TASK / "tests")],
        capture_output=True,
        check=True,
    )
    return image


def _verify(image: str, tmp_path: Path, agent_patch: str) -> dict[str, bool]:
    """Run the verifier the way Harbor does: a fresh offline box with the agent's diff."""
    logs = tmp_path / "logs"
    (logs / "artifacts").mkdir(parents=True)
    (logs / "artifacts" / "agent.diff").write_text(agent_patch)
    (logs / "verifier").mkdir()
    logs.chmod(0o777)
    (logs / "verifier").chmod(0o777)
    subprocess.run(
        ["docker", "run", "--rm", "--network=none", "--cap-drop=ALL"]
        + [f"--volume={logs}:/logs", image]
        + ["sh", "/tests/test.sh"],
        capture_output=True,
        check=True,
        timeout=2000,
    )
    reward = (logs / "verifier" / "reward.txt").read_text().strip()
    result = json.loads((logs / "verifier" / "score.json").read_text())
    assert reward == str(int(result["solved"]))
    return result


@pytest.mark.skipif(not _have_image(), reason=f"needs {IMAGE} and its exported task")
def test_reference_solution_scores_solved_and_nothing_else_does(
    verifier: str, tmp_path: Path
) -> None:
    solution = (TASK / "solution" / "solution.patch").read_text()
    assert _verify(verifier, tmp_path / "a", solution)["solved"]
    empty = _verify(verifier, tmp_path / "b", "")
    assert empty["patch_applies"] and not empty["fail_to_pass"] and not empty["solved"]
    planted = _verify(verifier, tmp_path / "c", solution + SKIP_EVERYTHING)
    assert planted["touched_tests"] and not planted["solved"]
