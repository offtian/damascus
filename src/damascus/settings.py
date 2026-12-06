"""Every tunable value of the box runtime in one place: paths, commands, models, limits and timeouts.

The dev worker, the reviewer and the gate box run inside a box, the orchestrator starts them, and
tests change values with `monkeypatch.setattr(settings, "NAME", ...)`, so each module reads
`settings.NAME` when it uses a value instead of copying it at import.

Standard library only: the gate box imports this file without the repository's packages.

Not here: what a box may do (`boxes.HARDENING`, how many local boxes run at once, the monthly
budget), because the eval runs import those and they belong to the box backend; the protected
path list, which is part of what the orchestrator enforces; and the prompts.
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
WORKER_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.worker")
REVIEWER_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.reviewer")
GATE_COMMAND = (AGENT_PYTHON, "-P", "-m", "damascus.gatebox")
PYTEST_COMMAND = ("pytest",)  # the repository's own, found on PATH

# The model. Every box reaches it through the relay and nothing else.
RELAY_URL = "http://relay:8080/v1"
LOCAL_MODEL = "qwen3.6:latest"  # the approved local model, for the dev worker and the reviewer
MAX_REPLY_TOKENS = 4096  # in one reply; a reply that reaches it was cut off
TEMPERATURE = 0.2  # set here because the default differs from model to model
LOST_CALL_RETRIES = 2  # extra asks when a reply announces a tool call and returns none

# The dev worker.
TEST_RESERVE_SECONDS = 180  # kept back from the budget for the final test run and the diff
TEST_TOOL_SECONDS = 900  # one run_tests call
TOOL_OUTPUT_CHARS = 4000  # of a tool's output, as the model sees it

# The reviewer.
REVIEW_MAX_TURNS = 20
REVIEW_MAX_TOKENS = 150_000
REVIEW_SECONDS = 15 * 60
REVIEW_REMINDERS = 2  # extra rounds when the model answers in prose instead of submitting
REVIEW_REQUEST_CHARS = 120_000  # of the compressed request; one argument is limited to 128 KiB

# The gate box answers with its exit status, so nothing the agent's code prints can change it.
# Any other status means the check could not be made.
GATE_SUITE_SECONDS = 1800
GATE_ACCEPTED_STATUS = 0
GATE_REJECTED_STATUS = 10

# The orchestrator's waits.
BOX_GRACE_SECONDS = 300  # how long a box outlives its worker's own deadline
SLOT_WAIT_SECONDS = 30  # between asks for a free local-model slot
