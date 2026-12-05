"""The ticket workflow: one durable Temporal workflow per ticket revision.

Build image -> dev box -> review box -> gate's own test run -> gate() -> PR -> wait for merge.
Each box is an activity, so a finished step is never re-run after an orchestrator restart.
"""

from datetime import timedelta
from enum import StrEnum

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from damascus.contracts import MAX_BOX_MINUTES, BoxResult, BoxStatus, Ticket, WorkPackage
    from damascus.gate import Decision, TestOutcome, Verdict, gate

TASK_QUEUE = "damascus-tickets"

# Paths that define what "passing" means; a patch touching one is aborted. Add graders, the
# red-team suite and extractor prompts here when those files exist.
PROTECTED_PATHS = ("src/damascus/gate.py", ".github/workflows/", "conftest.py")
_DIFF_HEADERS = (
    "diff --git ",
    "--- ",
    "+++ ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
)


def touches_protected_path(*patches: str) -> bool:
    # shortcut: substring match on diff header lines. It over-blocks (any path containing
    # "conftest.py") and never under-blocks; parse the diff properly if false aborts show up.
    return any(
        line.startswith(_DIFF_HEADERS) and any(path in line for path in PROTECTED_PATHS)
        for patch in patches
        for line in patch.splitlines()
    )


class TicketOutcome(StrEnum):
    MERGED = "MERGED"
    SENT_BACK = "SENT_BACK"  # ends the workflow; there is no retry loop yet
    ABORTED = "ABORTED"


# Activity contracts. None is implemented yet; a worker registers its own implementations
# under the same names, as the tests do.
# A retried activity must not create a second box or PR: implementations key the box name
# and PR branch on activity.info().workflow_id, which is unique per ticket revision.


@activity.defn
async def build_image(ticket: Ticket) -> str:
    raise NotImplementedError


@activity.defn
async def run_dev_box(package: WorkPackage, image: str) -> BoxResult:
    raise NotImplementedError


@activity.defn
async def run_review_box(ticket: Ticket, result: BoxResult, image: str) -> Verdict:
    raise NotImplementedError


@activity.defn
async def run_gate_tests(ticket: Ticket, result: BoxResult, image: str) -> TestOutcome:
    raise NotImplementedError


@activity.defn
async def open_pr(ticket: Ticket, result: BoxResult) -> str:
    raise NotImplementedError


_BOX = timedelta(minutes=MAX_BOX_MINUTES + 5)  # the box's own 60-minute TTL fires first
_RETRY = RetryPolicy(maximum_attempts=3)


def workflow_id(ticket: Ticket) -> str:
    """One workflow per ticket revision; Temporal refuses a second start with the same id."""
    return f"ticket-{ticket.ticket_id}-r{ticket.spec_revision}"


@workflow.defn
class TicketWorkflow:
    def __init__(self) -> None:
        self._merged = False

    @workflow.signal
    def merged(self) -> None:
        self._merged = True

    @workflow.run
    async def run(self, package: WorkPackage) -> TicketOutcome:
        ticket = package.ticket
        image = await workflow.execute_activity(
            build_image, ticket, start_to_close_timeout=_BOX, retry_policy=_RETRY
        )
        result = await workflow.execute_activity(
            run_dev_box, args=[package, image], start_to_close_timeout=_BOX, retry_policy=_RETRY
        )
        if result.status is not BoxStatus.COMPLETED:
            return TicketOutcome.ABORTED  # no patch worth reviewing; back to the human

        review = await workflow.execute_activity(
            run_review_box,
            args=[ticket, result, image],
            start_to_close_timeout=_BOX,
            retry_policy=_RETRY,
        )
        tests = await workflow.execute_activity(
            run_gate_tests,
            args=[ticket, result, image],
            start_to_close_timeout=_BOX,
            retry_policy=_RETRY,
        )
        decision = gate(
            protected_path_touched=touches_protected_path(result.patch, result.test_patch),
            review=review,
            gate_tests=tests,
        )
        match decision:
            case Decision.ABORT:
                return TicketOutcome.ABORTED
            case Decision.SEND_BACK:
                return TicketOutcome.SENT_BACK
            case Decision.PASS:
                pass

        await workflow.execute_activity(
            open_pr,
            args=[ticket, result],
            start_to_close_timeout=timedelta(minutes=5),
            retry_policy=_RETRY,
        )
        await workflow.wait_condition(lambda: self._merged)  # hours or days; the human merges
        return TicketOutcome.MERGED
