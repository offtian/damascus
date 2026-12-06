import shutil
import subprocess
from pathlib import Path

import pytest

from damascus.scoring import patch_paths, score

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


def test_patch_paths_reads_both_sides() -> None:
    assert patch_paths(PATCH) == {"src/agents/x.py", "tests/test_new.py"}


def test_touching_a_hidden_test_fails_without_running_anything(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "tests.patch").write_text(PATCH)
    result = score(tmp_path, "no-such-image", PATCH)
    assert result.touched_hidden_tests
    assert not result.solved


SKIP_EVERYTHING = """diff --git a/conftest.py b/conftest.py
new file mode 100644
--- /dev/null
+++ b/conftest.py
@@ -0,0 +1,6 @@
+import pytest
+
+
+def pytest_collection_modifyitems(items):
+    for item in items:
+        item.add_marker(pytest.mark.skip)
"""

TASK = Path(__file__).resolve().parents[1] / "data" / "tasks" / "openai-agents-python-6452"
IMAGE = "damascus-task:6452"


def _have_image() -> bool:
    if not TASK.exists() or shutil.which("docker") is None:
        return False
    found = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
    return found.returncode == 0


@pytest.mark.skipif(not _have_image(), reason=f"needs {IMAGE} and its exported task")
def test_reference_solution_scores_solved_and_no_patch_does_not() -> None:
    solution = (TASK / "solution" / "solution.patch").read_text()
    assert score(TASK, IMAGE, solution).solved
    empty = score(TASK, IMAGE, "")
    assert empty.patch_applies and not empty.fail_to_pass and not empty.solved
    # the reference fix plus a conftest that skips every test is not a solve
    assert not score(TASK, IMAGE, solution + SKIP_EVERYTHING).solved
