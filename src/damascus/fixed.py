"""Values that do not change from run to run: where things sit in a box and what each box runs.

The image built from the Dockerfile fixes these. The gate box's limit and exit statuses are here
too, and not in `settings`, because they decide what counts as passing: nothing in the
environment may change them.

Plain constants: nothing here reads the environment.
"""

from pathlib import Path

# Where things are inside a box. These match the image built from the Dockerfile.
SOURCE_REPO = Path("/repo")  # the image's checkout, on a read-only root
DEV_REPO = Path("/work/repo")  # the writable copy the dev worker edits and the gate box patches
REVIEW_REPO = Path("/work/review")  # the copy the reviewer reads, with the patches applied
BASELINE_FILE = Path("/opt/baseline/pytest.txt")  # what the suite passed when the image was built
TESTS_DIR = "tests"  # changes here are reported as the test patch

# What a box runs. The agent environment is apart from the repository's own, so the repository's
# packages and the worker's never see each other; `-P` keeps the working directory off the path.
AGENT_PYTHON = "/opt/agent/bin/python"
WORKER_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.agents.dev")
REVIEWER_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.agents.reviewer")
SPEC_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.agents.spec")
GATE_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.gatebox")
PYTEST_COMMAND = ("pytest",)  # the repository's own, found on PATH
PYTEST_PYTHON = "python"  # the interpreter `pytest` runs in, found on PATH

# The gate box answers with its exit status, so nothing the agent's code prints can change it.
# Any other status means the check could not be made.
GATE_SUITE_SECONDS = 1800
GATE_ACCEPTED_STATUS = 0
GATE_REJECTED_STATUS = 10
