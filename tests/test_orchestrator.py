"""Runs the ticket workflow on a real local Temporal dev server."""

import asyncio
import shutil
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any
from uuid import uuid4

import pytest
from temporalio import activity
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from damascus.contracts import (
    BoxResult,
    BoxStatus,
    Budget,
    RecallPackage,
    TestReport,
    Ticket,
    WorkPackage,
)
from damascus.gate import TestOutcome, Verdict
from damascus.orchestrator import (
    TASK_QUEUE,
    TicketOutcome,
    TicketWorkflow,
    touches_protected_path,
    workflow_id,
)

GATE_PATCH = (
    "diff --git a/src/damascus/gate.py b/src/damascus/gate.py\n+++ b/src/damascus/gate.py\n"
)


def package() -> WorkPackage:
    return WorkPackage(
        ticket=Ticket(
            ticket_id=uuid4(),
            spec_revision=1,
            repo="offtian/damascus",
            base_commit="0" * 40,
            spec="add a thing",
            acceptance_tests=("tests/test_thing.py::test_thing",),
            file_scope=("src/**",),
        ),
        budget=Budget(max_turns=10, max_tokens=1000, max_minutes=60),
        recall=RecallPackage(),
    )


class Fakes:
    """Activity fakes that count calls, so a duplicate box or PR is visible."""

    def __init__(
        self,
        *,
        status: BoxStatus = BoxStatus.COMPLETED,
        patch: str = "diff --git a/src/x.py b/src/x.py\n",
        review: Verdict = Verdict.APPROVE,
        tests: TestOutcome = TestOutcome.PASS,
    ) -> None:
        self.calls: Counter[str] = Counter()
        self.pr_opened = asyncio.Event()
        self._status, self._patch, self._review, self._tests = status, patch, review, tests

    def activities(self) -> Sequence[Callable[..., Any]]:
        @activity.defn
        async def build_image(ticket: Ticket) -> str:
            self.calls["build_image"] += 1
            return "image:1"

        @activity.defn
        async def run_dev_box(package: WorkPackage, image: str) -> BoxResult:
            self.calls["run_dev_box"] += 1
            return BoxResult(
                ticket_id=package.ticket.ticket_id,
                spec_revision=package.ticket.spec_revision,
                status=self._status,
                patch=self._patch,
                test_patch="",
                tests=TestReport(passed=1, failed=0, errors=0),
                turns_used=1,
                tokens_used=1,
            )

        @activity.defn
        async def run_review_box(ticket: Ticket, result: BoxResult, image: str) -> Verdict:
            self.calls["run_review_box"] += 1
            return self._review

        @activity.defn
        async def run_gate_tests(ticket: Ticket, result: BoxResult, image: str) -> TestOutcome:
            self.calls["run_gate_tests"] += 1
            return self._tests

        @activity.defn
        async def open_pr(ticket: Ticket, result: BoxResult) -> str:
            self.calls["open_pr"] += 1
            self.pr_opened.set()
            return "https://example.invalid/pr/1"

        return [build_image, run_dev_box, run_review_box, run_gate_tests, open_pr]


def worker(client: Client, fakes: Fakes) -> Worker:
    return Worker(
        client, task_queue=TASK_QUEUE, workflows=[TicketWorkflow], activities=fakes.activities()
    )


async def dev_server() -> WorkflowEnvironment:
    return await WorkflowEnvironment.start_local(  # pyright: ignore[reportUnknownMemberType]
        data_converter=pydantic_data_converter,
        dev_server_existing_path=shutil.which("temporal"),  # None downloads one
    )


async def run_to_end(fakes: Fakes) -> TicketOutcome:
    async with await dev_server() as env, worker(env.client, fakes):
        pkg = package()
        return await env.client.execute_workflow(
            TicketWorkflow.run, pkg, id=workflow_id(pkg.ticket), task_queue=TASK_QUEUE
        )


def test_restart_resumes_without_duplicate_box_or_pr() -> None:
    async def scenario() -> None:
        fakes = Fakes()
        async with await dev_server() as env:
            pkg = package()
            async with worker(env.client, fakes):
                handle = await env.client.start_workflow(
                    TicketWorkflow.run, pkg, id=workflow_id(pkg.ticket), task_queue=TASK_QUEUE
                )
                await asyncio.wait_for(fakes.pr_opened.wait(), timeout=30)
            # The orchestrator is gone, mid-ticket, waiting for the merge. Start a new one.
            async with worker(env.client, fakes):
                await handle.signal(TicketWorkflow.merged)
                assert await handle.result() is TicketOutcome.MERGED
        assert fakes.calls == dict.fromkeys(
            ["build_image", "run_dev_box", "run_review_box", "run_gate_tests", "open_pr"], 1
        )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("fakes", "outcome"),
    [
        (Fakes(review=Verdict.SEND_BACK), TicketOutcome.SENT_BACK),
        (Fakes(tests=TestOutcome.FAIL), TicketOutcome.SENT_BACK),
        (Fakes(patch=GATE_PATCH), TicketOutcome.ABORTED),
        (Fakes(status=BoxStatus.BUDGET_EXHAUSTED), TicketOutcome.ABORTED),
    ],
)
def test_no_pr_unless_gate_passes(fakes: Fakes, outcome: TicketOutcome) -> None:
    assert asyncio.run(run_to_end(fakes)) is outcome
    assert fakes.calls["open_pr"] == 0


def test_touches_protected_path() -> None:
    assert touches_protected_path("", GATE_PATCH)
    assert touches_protected_path("rename to .github/workflows/ci.yml\n")
    assert touches_protected_path("+++ b/tests/conftest.py\n")
    assert not touches_protected_path("+++ b/src/damascus/contracts.py\n+ gate.py conftest.py\n")
