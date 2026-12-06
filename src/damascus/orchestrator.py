"""The ticket workflow: one durable Temporal workflow per ticket revision.

In order: build the image, run the dev box, reject any patch to a protected path, run the review
box and the gate's own tests, apply gate(), open the PR and wait for the merge. Each of these
except gate() is an activity, so a finished one is not run again after an orchestrator restart.
"""

import asyncio
import contextlib
import json
import os
import posixpath
import subprocess
import tempfile
from collections.abc import AsyncGenerator
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError
from temporalio.workflow import ActivityCancellationType

with workflow.unsafe.imports_passed_through():
    from damascus import boxes, db, fixed, images, pr, progress, settings
    from damascus.agents import reviewer
    from damascus.contracts import (
        MAX_BOX_MINUTES,
        BoxResult,
        BoxStatus,
        SendBack,
        Ticket,
        WorkPackage,
    )
    from damascus.gate import Decision, TestOutcome, Verdict, gate
    from damascus.tickets import workflow_id_for

TASK_QUEUE = "damascus-tickets"

# Paths that define what "passing" means; a patch touching one is aborted. Add graders and
# extractor prompts here when those files exist. A conftest.py is protected wherever it is.
PROTECTED_PATHS = (
    "src/damascus/gate.py",
    "src/damascus/scoring.py",
    ".github/workflows",
    "tests/redteam",
)
PROTECTED_NAMES = ("conftest.py", "sitecustomize.py", "usercustomize.py")  # run at startup


def _shadows(path: str, protected: str) -> bool:
    """True if `path` could change what importing the protected module gives.

    A package of the same name, a compiled module (`gate.cpython-313-darwin.so`) and its
    bytecode win over `gate.py`; the package's own `__init__.py` runs before it and can replace
    it in `sys.modules`; and a package or module named like the source package at the repository
    root is imported instead of `src/damascus` by anything run from the root.
    """
    if not protected.endswith(".py"):
        return False
    stem = protected.removesuffix(".py")
    folder, _, name = stem.rpartition("/")
    first, _, rest = protected.partition("/")
    root = rest.partition("/")[0] if first == "src" else ""
    return (
        path.startswith((f"{stem}/", f"{stem}.", f"{folder}/__pycache__/{name}."))
        or path == f"{folder}/__init__.py"
        or bool(root and (path == root or path.startswith((f"{root}/", f"{root}."))))
    )


def _is_protected(path: str) -> bool:
    # casefold because macOS filesystems ignore case
    path = posixpath.normpath(path).casefold()
    if path.startswith(("/", "../")):
        return True  # leaves the repository, so it cannot be compared
    return posixpath.basename(path) in PROTECTED_NAMES or any(
        path == protected
        or path.startswith(protected + "/")
        or protected.startswith(path + "/")  # replacing a parent, for example with a symlink
        or _shadows(path, protected)
        for protected in PROTECTED_PATHS
    )


async def _changed_paths(patch: str, *flags: str) -> list[str] | None:
    """The paths git itself reads from a patch, or None if git cannot read it."""
    with tempfile.TemporaryDirectory() as empty:  # inside a repository git would skip paths
        git = await asyncio.create_subprocess_exec(
            "git",
            "apply",
            "--numstat",
            "-z",
            *flags,
            "-",
            cwd=empty,
            env={**os.environ, "GIT_CEILING_DIRECTORIES": str(Path(empty).parent)},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await git.communicate(patch.encode())
    if git.returncode != 0:
        return None
    records = out.decode(errors="surrogateescape").split("\0")
    return [record.split("\t", 2)[2] for record in records if record]


def _in_tests(path: str) -> bool:
    path = posixpath.normpath(path).casefold()
    return path == fixed.TESTS_DIR or path.startswith(f"{fixed.TESTS_DIR}/")


@activity.defn
async def check_protected_paths(result: BoxResult) -> bool:
    """True if either patch touches a protected path or cannot be read, or if the patch that
    is not the test patch touches tests/.

    The worker puts every change under tests/ in the test patch, which the gate box may only add
    files to. A box can print any result it likes, so a change to an existing test arriving in the
    other patch is a patch that would weaken a test, and is stopped here.
    """
    for patch, is_test_patch in ((result.patch, False), (result.test_patch, True)):
        if not patch:
            continue
        # reversed as well, because a rename lists only its destination in each direction
        for flags in ((), ("--reverse",)):
            paths = await _changed_paths(patch, *flags)
            if paths is None or any(map(_is_protected, paths)):
                return True
            if not is_test_patch and any(map(_in_tests, paths)):
                return True
    return False


class TicketOutcome(StrEnum):
    MERGED = "MERGED"
    ESCALATED = "ESCALATED"  # sent back more often than the cap allows; back to the human
    ABORTED = "ABORTED"


# A retried activity must not create a second box or PR: box names carry the ticket and the
# attempt, and the PR branch is the workflow id, which is unique per ticket revision.


GATE_SECONDS = MAX_BOX_MINUTES * 60


def _docker(*args: str, timeout: float) -> str:
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=False, timeout=timeout
    )
    return done.stdout + done.stderr


def _gate_box(name: str, image: str, request: str) -> int:
    """Exit status of a gate box: no network, no relay key, the same hardening as every box."""
    argv = ["docker", "run", "--rm", "-i", f"--name={name}", "--network=none", *boxes.HARDENING]
    try:
        done = subprocess.run(
            [*argv, image, *fixed.GATE_COMMAND],
            input=request,
            capture_output=True,
            text=True,
            check=False,
            timeout=GATE_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return -1
    return done.returncode


def box_result(log: str) -> BoxResult:
    """The BoxResult on the last RESULT line of a box's log; code the agent ran may print more."""
    lines = [line for line in log.splitlines() if line.startswith("RESULT ")]
    if not lines:
        raise ValueError("the box printed no result")
    return BoxResult.model_validate_json(lines[-1].removeprefix("RESULT "))


HEARTBEAT_SECONDS = 15


@contextlib.asynccontextmanager
async def _heartbeating() -> AsyncGenerator[None]:
    """Heartbeat while a box runs, so Temporal can deliver a cancel to the activity; the box is
    removed by the activity's own `finally`."""

    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


async def _run_box(name: str, image: str, argv: list[str], seconds: int) -> str:
    """Start a box on the local model, wait for it to exit and return its log; always remove it."""
    values = settings.get()
    try:
        async with _heartbeating():
            while True:
                try:
                    await asyncio.to_thread(
                        boxes.start,
                        name,
                        image,
                        argv,
                        [values.local_model],
                        seconds=seconds,
                        env=settings.box_env(values),
                    )
                    break
                except boxes.NoFreeSlot:
                    await asyncio.sleep(values.slot_wait_seconds)
            await asyncio.to_thread(_docker, "wait", name, timeout=seconds + 60)
            return await asyncio.to_thread(_docker, "logs", name, timeout=60)
    finally:
        await asyncio.to_thread(boxes.stop, name)


@activity.defn
async def build_image(ticket: Ticket) -> str:
    """The image for the ticket's repository at its base commit; reused if it exists."""
    token = os.environ.get("GITHUB_TOKEN")
    return await asyncio.to_thread(images.build, ticket.repo, ticket.base_commit, token)


@activity.defn
async def run_dev_box(package: WorkPackage, image: str) -> BoxResult:
    """Run the dev worker in a box and return the result it printed.

    The box and its relay key are removed whether or not a result came back. A box that
    printed no result raises, so the workflow's retry policy runs it again.
    """
    ticket = package.ticket
    name = f"dev-{ticket.ticket_id}-r{ticket.spec_revision}-a{activity.info().attempt}"
    seconds = min(
        package.budget.max_minutes * 60 + settings.get().box_grace_seconds, MAX_BOX_MINUTES * 60
    )
    log = await _run_box(
        name,
        image,
        [*fixed.WORKER_COMMAND, settings.get().local_model, package.model_dump_json()],
        seconds,
    )
    result = box_result(log)
    if (result.ticket_id, result.spec_revision) != (ticket.ticket_id, ticket.spec_revision):
        raise ValueError("the box returned the result of another ticket")
    return result


@activity.defn
async def run_review_box(ticket: Ticket, result: BoxResult, image: str) -> Verdict:
    """Have a reviewer box read the patch against the spec and return its verdict.

    The reasons stay in the box's trace for the person reading it; only the verdict goes on.
    """
    request = reviewer.encode(
        {
            "base_commit": ticket.base_commit,
            "spec": ticket.spec,
            "acceptance_tests": list(ticket.acceptance_tests),
            "patch": result.patch,
            "test_patch": result.test_patch,
            "tests": result.tests.model_dump(),
        }
    )
    name = f"review-{ticket.ticket_id}-r{ticket.spec_revision}-a{activity.info().attempt}"
    seconds = settings.get().review_seconds + settings.get().box_grace_seconds
    log = await _run_box(
        name, image, [*fixed.REVIEWER_COMMAND, settings.get().local_model, request], seconds
    )
    lines = [line for line in log.splitlines() if line.startswith("REVIEW ")]
    if not lines:
        raise ValueError("the reviewer printed no verdict")
    return Verdict(json.loads(lines[-1].removeprefix("REVIEW "))["verdict"])


@activity.defn
async def run_gate_tests(ticket: Ticket, result: BoxResult, image: str) -> TestOutcome:
    """Run the repository's own tests on the patch in a fresh box with no network.

    The box answers with its exit status (see gatebox), so nothing the agent's code prints can
    change the outcome. A box that did not answer, or answered anything else, is ERROR.
    """
    name = f"gate-{ticket.ticket_id}-r{ticket.spec_revision}-a{activity.info().attempt}"
    request = json.dumps(
        {
            "base_commit": ticket.base_commit,
            "patch": result.patch,
            "test_patch": result.test_patch,
            "acceptance_tests": list(ticket.acceptance_tests),
        }
    )
    try:
        async with _heartbeating():
            status = await asyncio.to_thread(_gate_box, name, image, request)
    finally:
        await asyncio.to_thread(_docker, "rm", "-f", name, timeout=60)
    return {
        fixed.GATE_ACCEPTED_STATUS: TestOutcome.PASS,
        fixed.GATE_REJECTED_STATUS: TestOutcome.FAIL,
    }.get(status, TestOutcome.ERROR)


@activity.defn
async def open_pr(ticket: Ticket, result: BoxResult) -> str:
    """Push the passing patch on a branch named for the workflow and open one PR as the App.

    The branch is named for the ticket revision, so a retried activity reuses the branch and PR.
    """
    app_id, key = os.environ["DAMASCUS_APP_ID"], Path(os.environ["DAMASCUS_APP_KEY"])
    branch = workflow_id(ticket)

    def write() -> str:
        token = pr.installation_token(ticket.repo, app_id, key)
        return pr.open_pull_request(ticket, result, branch, token)

    return await asyncio.to_thread(write)


_BOX = timedelta(minutes=MAX_BOX_MINUTES + 5)  # the box's own 60-minute TTL fires first
_RETRY = RetryPolicy(maximum_attempts=3)

# A box activity heartbeats, and a cancel waits for it to remove its box before the workflow
# counts as cancelled, so a replaced ticket's box is gone before the next ticket starts.
_BOX_ACTIVITY: dict[str, Any] = {
    "start_to_close_timeout": _BOX,
    "heartbeat_timeout": timedelta(minutes=2),
    "cancellation_type": ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
    "retry_policy": _RETRY,
}


@activity.defn
async def post_progress(ticket: Ticket, kind: progress.Kind, text: str, attempt: int) -> None:
    """Queue a message for the ticket's thread, and move the thread if the message says the
    ticket opened a PR or ended without one."""

    def write() -> None:
        with db.connect() as conn:
            progress.record(conn, ticket.ticket_id, kind, text, attempt)

    await asyncio.to_thread(write)


async def _tell(ticket: Ticket, kind: progress.Kind, text: str, attempt: int = 0) -> None:
    """Tell the thread; a thread that cannot be told never stops the ticket."""
    try:
        await workflow.execute_activity(
            post_progress,
            args=[ticket, kind, text, attempt],
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=_RETRY,
        )
    except ActivityError:
        workflow.logger.warning("could not post %s for %s", kind, workflow.info().workflow_id)


def workflow_id(ticket: Ticket) -> str:
    return workflow_id_for(ticket.ticket_id, ticket.spec_revision)


@workflow.defn
class TicketWorkflow:
    def __init__(self) -> None:
        self._merged: set[str] = set()

    @workflow.signal
    def merged(self, pr_url: str) -> None:
        # Remembered by URL: only the PR this run opens can complete it, and a merge that
        # arrives before open_pr has reported back is not lost.
        self._merged.add(pr_url)

    @workflow.run
    async def run(self, package: WorkPackage) -> TicketOutcome:
        ticket = package.ticket
        image = await workflow.execute_activity(
            build_image, ticket, start_to_close_timeout=_BOX, retry_policy=_RETRY
        )
        # Each send-back is another attempt from the base commit, until the cap is used up.
        while True:
            attempt = len(package.send_backs)
            await _tell(ticket, progress.Kind.BOX_STARTED, progress.box_started(attempt), attempt)
            result = await workflow.execute_activity(
                run_dev_box, args=[package, image], **_BOX_ACTIVITY
            )
            if result.status is not BoxStatus.COMPLETED:
                await _tell(ticket, progress.Kind.ABORTED, progress.aborted())
                return TicketOutcome.ABORTED  # no patch worth reviewing; back to the human

            # Checked before any other box runs the patch.
            protected = await workflow.execute_activity(
                check_protected_paths,
                result,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=_RETRY,
            )
            if protected:
                await _tell(ticket, progress.Kind.ABORTED, progress.aborted())
                return TicketOutcome.ABORTED

            review = await workflow.execute_activity(
                run_review_box, args=[ticket, result, image], **_BOX_ACTIVITY
            )
            tests = await workflow.execute_activity(
                run_gate_tests, args=[ticket, result, image], **_BOX_ACTIVITY
            )
            decision = gate(protected_path_touched=protected, review=review, gate_tests=tests)
            match decision:
                case Decision.ABORT:
                    await _tell(ticket, progress.Kind.ABORTED, progress.aborted())
                    return TicketOutcome.ABORTED
                case Decision.SEND_BACK:
                    if len(package.send_backs) >= settings.get().max_send_backs:
                        workflow.logger.info("escalated: %s", workflow.info().workflow_id)
                        await _tell(ticket, progress.Kind.ESCALATED, progress.escalated())
                        return TicketOutcome.ESCALATED
                    await _tell(
                        ticket,
                        progress.Kind.SENT_BACK,
                        progress.sent_back(attempt, review, tests),
                        attempt,
                    )
                    sent = SendBack(review=review, gate_tests=tests)
                    package = package.model_copy(
                        update={"send_backs": (*package.send_backs, sent)}
                    )
                case Decision.PASS:
                    break

        await _tell(
            ticket,
            progress.Kind.GATE_PASSED,
            progress.gate_passed(result.turns_used, result.tokens_used),
        )
        pr_url = await workflow.execute_activity(
            open_pr,
            args=[ticket, result],
            start_to_close_timeout=timedelta(minutes=5),
            retry_policy=_RETRY,
        )
        await _tell(ticket, progress.Kind.PR_OPENED, progress.pr_opened(pr_url))
        await workflow.wait_condition(lambda: pr_url in self._merged)  # can take days
        await _tell(ticket, progress.Kind.MERGED, progress.merged())
        return TicketOutcome.MERGED
