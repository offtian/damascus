"""Starting and cancelling ticket workflows on a real local Temporal dev server."""

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

from temporalio import activity
from temporalio.worker import Worker
from test_orchestrator import dev_server, package

from damascus import progress
from damascus.contracts import BoxResult, Ticket, WorkPackage
from damascus.orchestrator import TASK_QUEUE, TicketWorkflow, check_protected_paths
from damascus.tickets import TemporalBuilds


class SlowBox:
    """A dev box that runs until it is cancelled, then takes a moment to remove itself."""

    def __init__(self) -> None:
        self.running = asyncio.Event()
        self.removed = False
        self.starts = 0

    def activities(self) -> Sequence[Callable[..., Any]]:
        @activity.defn
        async def build_image(ticket: Ticket) -> str:
            return "image:1"

        @activity.defn
        async def run_dev_box(package: WorkPackage, image: str) -> BoxResult:
            self.starts += 1
            self.running.set()
            try:
                while True:
                    activity.heartbeat()
                    await asyncio.sleep(0.1)
            finally:
                await asyncio.sleep(0.5)  # `docker rm -f` takes time
                self.removed = True

        @activity.defn
        async def post_progress(
            ticket: Ticket, kind: progress.Kind, text: str, attempt: int
        ) -> None:
            return None

        return [build_image, run_dev_box, post_progress, check_protected_paths]


def test_cancel_returns_only_after_the_box_is_gone() -> None:
    box = SlowBox()

    async def scenario() -> None:
        async with await dev_server() as env:
            builds = TemporalBuilds(env.client, TASK_QUEUE)
            pkg = package()
            async with Worker(
                env.client,
                task_queue=TASK_QUEUE,
                workflows=[TicketWorkflow],
                activities=box.activities(),
            ):
                await builds.start(pkg)
                await builds.start(pkg)  # a repeated start is the same workflow
                await asyncio.wait_for(box.running.wait(), timeout=30)
                assert not box.removed
                await builds.cancel(pkg.ticket.ticket_id, pkg.ticket.spec_revision)
                assert box.removed
                # Cancelling a finished ticket, or one that never ran, is not an error, and a
                # finished ticket is not started again.
                await builds.cancel(pkg.ticket.ticket_id, pkg.ticket.spec_revision)
                await builds.cancel(package().ticket.ticket_id, 1)
                await builds.start(pkg)
                await asyncio.sleep(0.5)
        assert box.starts == 1

    asyncio.run(scenario())
