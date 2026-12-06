"""Starting, cancelling and signalling the ticket workflows, as the Slack handlers need them.

`Builds` is what the handlers ask for; `TemporalBuilds` does it on the local Temporal server. A
ticket's workflow id is derived from its id and revision, so asking for the same ticket twice
starts one workflow, and a finished one is never started again.
"""

import contextlib
from typing import Protocol
from uuid import UUID

from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import CancelledError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from damascus import settings
from damascus.contracts import WorkPackage


async def connect() -> Client:
    """A client for the Temporal server in the settings; every process that starts, signals or
    runs ticket workflows gets its client here, so the address is set in one place."""
    values = settings.get()
    return await Client.connect(
        values.temporal_address,
        namespace=values.temporal_namespace,
        data_converter=pydantic_data_converter,
    )


def workflow_id_for(ticket_id: UUID, spec_revision: int) -> str:
    """One workflow per ticket revision; Temporal refuses a second start with the same id."""
    return f"ticket-{ticket_id}-r{spec_revision}"


class Builds(Protocol):
    async def start(self, package: WorkPackage) -> None:
        """Start the ticket's workflow; nothing happens if it was started before."""
        ...

    async def cancel(self, ticket_id: UUID, spec_revision: int) -> None:
        """Return only once the ticket's workflow has stopped and its box is gone; nothing
        happens if it never ran or has finished."""
        ...

    async def merged(self, ticket_id: UUID, spec_revision: int, pr_url: str) -> None:
        """Tell the ticket's workflow that its pull request merged."""
        ...


class TemporalBuilds:
    def __init__(self, client: Client, task_queue: str) -> None:
        self._client = client
        self._task_queue = task_queue

    async def start(self, package: WorkPackage) -> None:
        # Imported here: the workflow module is loaded by the worker, not by every caller.
        from damascus.orchestrator import TicketWorkflow

        ticket = package.ticket
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await self._client.start_workflow(
                TicketWorkflow.run,
                package,
                id=workflow_id_for(ticket.ticket_id, ticket.spec_revision),
                task_queue=self._task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )

    async def cancel(self, ticket_id: UUID, spec_revision: int) -> None:
        handle = self._client.get_workflow_handle(workflow_id_for(ticket_id, spec_revision))
        try:
            await handle.cancel()
            await handle.result()  # returns when the workflow has ended, whichever way
        except WorkflowFailureError as error:
            if not isinstance(error.cause, CancelledError):
                raise
        except RPCError as error:
            if error.status is not RPCStatusCode.NOT_FOUND:
                raise

    async def merged(self, ticket_id: UUID, spec_revision: int, pr_url: str) -> None:
        from damascus.orchestrator import TicketWorkflow

        handle = self._client.get_workflow_handle(workflow_id_for(ticket_id, spec_revision))
        await handle.signal(TicketWorkflow.merged, pr_url)
