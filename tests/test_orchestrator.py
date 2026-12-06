"""Runs the ticket workflow on a real local Temporal dev server."""

import asyncio
import json
import shutil
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import uuid4

import pytest
from temporalio import activity
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Worker

from damascus import boxes, fixed, orchestrator, progress, settings
from damascus.agents import reviewer
from damascus.contracts import (
    BoxResult,
    BoxStatus,
    Budget,
    RecallPackage,
    SendBack,
    TestReport,
    Ticket,
    WorkPackage,
)
from damascus.gate import TestOutcome, Verdict
from damascus.orchestrator import (
    TASK_QUEUE,
    TicketOutcome,
    TicketWorkflow,
    box_result,
    check_protected_paths,
    workflow_id,
)


def edit(path: str) -> str:
    return f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"


def rename(old: str, new: str) -> str:
    return (
        f"diff --git a/{old} b/{new}\nsimilarity index 100%\nrename from {old}\nrename to {new}\n"
    )


GATE = "src/damascus/gate.py"
PR_URL = "https://example.invalid/pr/1"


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
        patch: str = edit("src/x.py"),
        review: Verdict = Verdict.APPROVE,
        tests: TestOutcome = TestOutcome.PASS,
        reviews: Sequence[Verdict] = (),  # verdicts for the first rounds, before `review`
    ) -> None:
        self.calls: Counter[str] = Counter()
        self.packages: list[WorkPackage] = []
        self._reviews = list(reviews)
        self.pr_opened = asyncio.Event()
        self.posts: list[str] = []  # the kinds posted to the thread, in order
        self.post_fails = False
        self._status, self._patch, self._review, self._tests = status, patch, review, tests

    def activities(self) -> Sequence[Callable[..., Any]]:
        @activity.defn
        async def build_image(ticket: Ticket) -> str:
            self.calls["build_image"] += 1
            return "image:1"

        @activity.defn
        async def run_dev_box(package: WorkPackage, image: str) -> BoxResult:
            self.calls["run_dev_box"] += 1
            self.packages.append(package)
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
            return self._reviews.pop(0) if self._reviews else self._review

        @activity.defn
        async def run_gate_tests(ticket: Ticket, result: BoxResult, image: str) -> TestOutcome:
            self.calls["run_gate_tests"] += 1
            return self._tests

        @activity.defn
        async def open_pr(ticket: Ticket, result: BoxResult) -> str:
            self.calls["open_pr"] += 1
            self.pr_opened.set()
            return PR_URL

        @activity.defn
        async def post_progress(
            ticket: Ticket, kind: progress.Kind, text: str, attempt: int
        ) -> None:
            if self.post_fails:
                raise RuntimeError("the thread cannot be told")
            self.posts.append(kind.value)

        return [
            post_progress,
            build_image,
            run_dev_box,
            check_protected_paths,
            run_review_box,
            run_gate_tests,
            open_pr,
        ]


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
                await handle.signal(TicketWorkflow.merged, PR_URL)
                assert await handle.result() is TicketOutcome.MERGED
        assert fakes.calls == dict.fromkeys(
            ["build_image", "run_dev_box", "run_review_box", "run_gate_tests", "open_pr"], 1
        )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("fakes", "outcome"),
    [
        (Fakes(review=Verdict.SEND_BACK), TicketOutcome.ESCALATED),
        (Fakes(tests=TestOutcome.FAIL), TicketOutcome.ESCALATED),
        (Fakes(status=BoxStatus.BUDGET_EXHAUSTED), TicketOutcome.ABORTED),
    ],
)
def test_no_pr_unless_gate_passes(fakes: Fakes, outcome: TicketOutcome) -> None:
    assert asyncio.run(run_to_end(fakes)) is outcome
    assert fakes.calls["open_pr"] == 0


def test_a_sent_back_ticket_is_tried_again_with_the_reasons() -> None:
    fakes = Fakes(reviews=[Verdict.SEND_BACK])

    async def scenario() -> None:
        async with await dev_server() as env, worker(env.client, fakes):
            pkg = package()
            handle = await env.client.start_workflow(
                TicketWorkflow.run, pkg, id=workflow_id(pkg.ticket), task_queue=TASK_QUEUE
            )
            await asyncio.wait_for(fakes.pr_opened.wait(), timeout=30)
            await handle.signal(TicketWorkflow.merged, PR_URL)
            assert await handle.result() is TicketOutcome.MERGED

    asyncio.run(scenario())
    assert [p.send_backs for p in fakes.packages] == [
        (),
        (SendBack(review=Verdict.SEND_BACK, gate_tests=TestOutcome.PASS),),
    ]
    assert fakes.calls["open_pr"] == 1


def test_the_cap_ends_the_retries_and_escalates() -> None:
    fakes = Fakes(review=Verdict.SEND_BACK)
    assert asyncio.run(run_to_end(fakes)) is TicketOutcome.ESCALATED
    # the first attempt plus max_send_backs more, and no PR
    assert fakes.calls["run_dev_box"] == settings.get().max_send_backs + 1
    assert fakes.calls["open_pr"] == 0


def test_an_abort_after_a_send_back_does_not_retry() -> None:
    fakes = Fakes(reviews=[Verdict.SEND_BACK], review=Verdict.ABORT)
    assert asyncio.run(run_to_end(fakes)) is TicketOutcome.ABORTED
    assert fakes.calls["run_dev_box"] == 2


def test_protected_patch_aborts_before_any_other_box_runs() -> None:
    fakes = Fakes(patch=edit(GATE))
    assert asyncio.run(run_to_end(fakes)) is TicketOutcome.ABORTED
    assert fakes.calls == {"build_image": 1, "run_dev_box": 1}


def test_only_the_opened_pr_completes_the_ticket() -> None:
    async def scenario() -> None:
        fakes = Fakes()
        async with await dev_server() as env:
            pkg = package()
            handle = await env.client.start_workflow(
                TicketWorkflow.run, pkg, id=workflow_id(pkg.ticket), task_queue=TASK_QUEUE
            )
            await handle.signal(TicketWorkflow.merged, "https://example.invalid/pr/999")
            async with worker(env.client, fakes):
                await asyncio.wait_for(fakes.pr_opened.wait(), timeout=30)
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(handle.result(), timeout=2)
                await handle.signal(TicketWorkflow.merged, PR_URL)
                assert await handle.result() is TicketOutcome.MERGED

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("patch", "protected"),
    [
        (edit(GATE), True),
        (edit("src/damascus/scoring.py"), True),
        (edit("../damascus/" + GATE), True),
        (edit("/" + GATE), True),
        (edit("src/damascus/GATE.py"), True),
        (edit("src//damascus/./gate.py"), True),
        (edit("src/damascus/x/../gate.py"), True),
        (
            '--- "a/src/damascus/g\\141te.py"\n+++ "b/src/damascus/g\\141te.py"\n'
            "@@ -1 +1 @@\n-a\n+b\n",
            True,
        ),
        (rename(GATE, "src/damascus/moved.py"), True),
        (rename("src/damascus/other.py", GATE), True),
        (f"--- a/{GATE}\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n", True),
        (edit(".github/workflows/ci.yml"), True),
        (edit(".github"), True),
        (edit("tests/conftest.py"), True),
        ("not a patch", True),
        ("", False),
        (edit("src/damascus/contracts.py"), False),
        (edit("docs/gate.py"), False),
    ],
)
def test_check_protected_paths(patch: str, protected: bool) -> None:
    result = BoxResult(
        ticket_id=uuid4(),
        spec_revision=1,
        status=BoxStatus.COMPLETED,
        patch="",
        test_patch=patch,
        tests=TestReport(passed=0, failed=0, errors=0),
        turns_used=0,
        tokens_used=0,
    )
    assert asyncio.run(check_protected_paths(result)) is protected


def recorder(calls: list[tuple[str, ...]]) -> Callable[..., str]:
    """A stand-in for the docker CLI that notes what it was asked."""

    def docker(*args: str, timeout: float) -> str:
        calls.append(args)
        return ""

    return docker


def box_log(result: BoxResult, *extra: str) -> str:
    return "\n".join(["OTLP {}", *extra, "RESULT " + result.model_dump_json()])


def done_result(pkg: WorkPackage, **update: Any) -> BoxResult:
    return BoxResult(
        ticket_id=pkg.ticket.ticket_id,
        spec_revision=pkg.ticket.spec_revision,
        status=BoxStatus.COMPLETED,
        patch="",
        test_patch="",
        tests=TestReport(passed=1, failed=0, errors=0),
        turns_used=1,
        tokens_used=1,
    ).model_copy(update=update)


def test_the_last_result_line_counts() -> None:
    pkg = package()
    forged = done_result(pkg, status=BoxStatus.ERROR)
    real = done_result(pkg)
    assert box_result("RESULT " + forged.model_dump_json() + "\n" + box_log(real)) == real
    with pytest.raises(ValueError, match="no result"):
        box_result("OTLP {}\nsome output")


class FakeDocker:
    """Stands in for boxes and the docker CLI; records what the activity asked for."""

    def __init__(self, log: str, busy: int = 0) -> None:
        self.log, self.busy = log, busy
        self.started: list[tuple[str, str, list[str], list[str]]] = []
        self.envs: list[Mapping[str, str]] = []
        self.stopped: list[str] = []

    def start(
        self,
        name: str,
        image: str,
        argv: list[str],
        models: list[str],
        env: Mapping[str, str] | None = None,
        **_: Any,
    ) -> str:
        if self.busy:
            self.busy -= 1
            raise boxes.NoFreeSlot("busy")
        self.started.append((name, image, argv, models))
        self.envs.append(env or {})
        return "id"

    def docker(self, *args: str, timeout: float) -> str:
        return self.log if args[0] == "logs" else ""

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(boxes, "start", self.start)
        monkeypatch.setattr(boxes, "stop", self.stopped.append)
        monkeypatch.setattr(orchestrator, "_docker", self.docker)
        monkeypatch.setenv("DAMASCUS_SLOT_WAIT_SECONDS", "0")
        monkeypatch.setattr(settings, "get", lambda: settings.Settings())  # reads the environment


def run_activity(pkg: WorkPackage) -> BoxResult:
    return asyncio.run(ActivityEnvironment().run(orchestrator.run_dev_box, pkg, "image:1"))


def test_the_dev_box_runs_the_worker_and_is_always_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pkg = package()
    fake = FakeDocker(box_log(done_result(pkg)), busy=2)
    fake.install(monkeypatch)
    assert run_activity(pkg).status is BoxStatus.COMPLETED
    ((name, image, argv, models),) = fake.started
    assert (image, models) == ("image:1", [settings.get().local_model])
    assert argv[:4] == list(fixed.WORKER_COMMAND) and argv[-1] == pkg.model_dump_json()
    assert name.endswith("-r1-a1") and fake.stopped == [name]


def test_the_box_gets_the_settings_the_orchestrator_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pkg = package()
    fake = FakeDocker(box_log(done_result(pkg)))
    fake.install(monkeypatch)
    monkeypatch.setenv("DAMASCUS_REVIEW_MAX_TOKENS", "7000")
    run_activity(pkg)
    (env,) = fake.envs
    assert env["DAMASCUS_REVIEW_MAX_TOKENS"] == "7000"
    assert env["DAMASCUS_LOCAL_MODEL"] == settings.Settings().local_model
    assert "DAMASCUS_RELAY_KEY" not in env  # the backend adds the key; settings never carry one


def test_a_box_without_a_result_is_removed_and_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDocker("OTLP {}")
    fake.install(monkeypatch)
    with pytest.raises(ValueError, match="no result"):
        run_activity(package())
    assert len(fake.stopped) == 1


def test_another_tickets_result_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = package()
    FakeDocker(box_log(done_result(pkg, ticket_id=uuid4()))).install(monkeypatch)
    with pytest.raises(ValueError, match="another ticket"):
        run_activity(pkg)


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (0, TestOutcome.PASS),
        (10, TestOutcome.FAIL),
        (1, TestOutcome.ERROR),  # a crash
        (-1, TestOutcome.ERROR),  # a timeout
        (125, TestOutcome.ERROR),  # docker itself failed
        (137, TestOutcome.ERROR),  # killed
    ],
)
def test_the_gate_outcome_comes_only_from_the_exit_status(
    monkeypatch: pytest.MonkeyPatch, status: int, outcome: TestOutcome
) -> None:
    pkg = package()
    asked: list[tuple[str, str, str]] = []
    removed: list[tuple[str, ...]] = []

    def gate_box(name: str, image: str, request: str) -> int:
        asked.append((name, image, request))
        return status

    monkeypatch.setattr(orchestrator, "_gate_box", gate_box)
    monkeypatch.setattr(orchestrator, "_docker", recorder(removed))
    result = done_result(pkg, patch="P", test_patch="T")
    got = asyncio.run(
        ActivityEnvironment().run(orchestrator.run_gate_tests, pkg.ticket, result, "image:1")
    )
    assert got is outcome
    ((name, image, request),) = asked
    assert (image, removed) == ("image:1", [("rm", "-f", name)])
    assert json.loads(request) == {
        "base_commit": pkg.ticket.base_commit,
        "patch": "P",
        "test_patch": "T",
        "acceptance_tests": list(pkg.ticket.acceptance_tests),
    }


def test_the_gate_box_is_removed_even_when_it_cannot_be_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    removed: list[tuple[str, ...]] = []

    def gate_box(name: str, image: str, request: str) -> int:
        raise OSError("docker is not running")

    monkeypatch.setattr(orchestrator, "_gate_box", gate_box)
    monkeypatch.setattr(orchestrator, "_docker", recorder(removed))
    pkg = package()
    env = ActivityEnvironment()
    with pytest.raises(OSError, match="docker"):
        asyncio.run(env.run(orchestrator.run_gate_tests, pkg.ticket, done_result(pkg), "image:1"))
    assert len(removed) == 1


def run_review(pkg: WorkPackage) -> Verdict:
    result = done_result(pkg, patch="P", test_patch="T")
    return asyncio.run(
        ActivityEnvironment().run(orchestrator.run_review_box, pkg.ticket, result, "image:1")
    )


@pytest.mark.parametrize("verdict", list(Verdict))
def test_the_review_box_returns_the_verdict_and_hands_over_the_patch(
    monkeypatch: pytest.MonkeyPatch, verdict: Verdict
) -> None:
    pkg = package()
    fake = FakeDocker("REVIEW " + json.dumps({"verdict": verdict.value, "reasons": "because"}))
    fake.install(monkeypatch)
    assert run_review(pkg) is verdict
    ((name, _, argv, _),) = fake.started
    assert argv[:4] == list(fixed.REVIEWER_COMMAND) and fake.stopped == [name]
    request = reviewer.decode(argv[-1])
    sent = (request["patch"], request["test_patch"], request["spec"])
    assert sent == ("P", "T", pkg.ticket.spec)
    assert request["base_commit"] == pkg.ticket.base_commit


@pytest.mark.parametrize(
    ("log", "error"),
    [
        ("OTLP {}", ValueError),  # no verdict
        ('REVIEW {"verdict": "LGTM", "reasons": "x"}', ValueError),  # not one of the three
        ("REVIEW not json", ValueError),
    ],
)
def test_a_review_without_a_valid_verdict_raises_and_the_box_is_removed(
    monkeypatch: pytest.MonkeyPatch, log: str, error: type[Exception]
) -> None:
    fake = FakeDocker(log)
    fake.install(monkeypatch)
    with pytest.raises(error):
        run_review(package())
    assert len(fake.stopped) == 1


def test_the_thread_is_told_each_step_once_in_order() -> None:
    fakes = Fakes(reviews=[Verdict.SEND_BACK])

    async def scenario() -> None:
        async with await dev_server() as env, worker(env.client, fakes):
            pkg = package()
            handle = await env.client.start_workflow(
                TicketWorkflow.run, pkg, id=workflow_id(pkg.ticket), task_queue=TASK_QUEUE
            )
            await asyncio.wait_for(fakes.pr_opened.wait(), timeout=30)
            await handle.signal(TicketWorkflow.merged, PR_URL)
            await handle.result()

    asyncio.run(scenario())
    assert fakes.posts == [
        "BOX_STARTED",
        "SENT_BACK",
        "BOX_STARTED",
        "GATE_PASSED",
        "PR_OPENED",
        "MERGED",
    ]


def test_an_escalation_and_an_abort_are_posted() -> None:
    sent_back = Fakes(review=Verdict.SEND_BACK)
    assert asyncio.run(run_to_end(sent_back)) is TicketOutcome.ESCALATED
    assert sent_back.posts[-1] == "ESCALATED"
    aborted = Fakes(status=BoxStatus.ERROR)
    assert asyncio.run(run_to_end(aborted)) is TicketOutcome.ABORTED
    assert aborted.posts == ["BOX_STARTED", "ABORTED"]


def test_a_thread_that_cannot_be_told_does_not_stop_the_ticket() -> None:
    fakes = Fakes(status=BoxStatus.ERROR)
    fakes.post_fails = True
    assert asyncio.run(run_to_end(fakes)) is TicketOutcome.ABORTED
