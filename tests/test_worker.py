"""The dev worker, driven by a scripted model through the real Agents SDK runner.

Git and pytest are real, in a throwaway repository; no relay or Docker is involved.
"""

import asyncio
import itertools
import json
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import agents
import pytest
from agents import Model, ModelResponse, Usage
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from damascus import worker
from damascus.contracts import (
    BoxResult,
    BoxStatus,
    Budget,
    Learning,
    Provenance,
    RecallPackage,
    Ticket,
    WorkPackage,
)
from damascus.orchestrator import check_protected_paths

BROKEN = "def median(xs):\n    xs = sorted(xs)\n    return xs[len(xs) // 2]\n"
FIXED = (
    "def median(xs):\n    xs = sorted(xs)\n    mid = len(xs) // 2\n"
    "    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2\n"
)
TESTS = (
    "from calc import median\n\n"
    "def test_odd():\n    assert median([3, 1, 2]) == 2\n\n"
    "def test_even():\n    assert median([4, 1, 3, 2]) == 2.5\n"
)


@pytest.fixture(autouse=True)
def quiet_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    agents.set_tracing_disabled(True)
    monkeypatch.setattr(worker, "PYTEST", (sys.executable, "-m", "pytest"))


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text(BROKEN)
    (repo / "tests" / "test_calc.py").write_text(TESTS)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


def package_for(source: Path, **budget: int) -> WorkPackage:
    limits = {"max_turns": 10, "max_tokens": 10_000, "max_minutes": 10} | budget
    return WorkPackage(
        ticket=Ticket(
            ticket_id=uuid4(),
            spec_revision=1,
            repo="offtian/damascus",
            base_commit=git(source, "rev-parse", "HEAD"),
            spec="median of an even number of values is the mean of the middle two",
            acceptance_tests=("tests/test_calc.py",),
            file_scope=("calc.py",),
        ),
        budget=Budget(**limits),
        recall=RecallPackage(),
    )


def call(name: str, **arguments: Any) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(
        type="function_call", call_id=uuid4().hex, name=name, arguments=json.dumps(arguments)
    )


def say(text: str) -> ResponseOutputMessage:
    content = ResponseOutputText(type="output_text", text=text, annotations=[])
    return ResponseOutputMessage(
        id=uuid4().hex, type="message", role="assistant", status="completed", content=[content]
    )


def reply(item: Any, tokens: int = 100, output: int = 10) -> ModelResponse:
    usage = Usage(total_tokens=tokens, output_tokens=output)
    return ModelResponse(output=[item], usage=usage, response_id=None)


class Scripted(Model):
    """Answers with the given replies in order, after waiting `delay` seconds."""

    def __init__(self, replies: Iterable[ModelResponse], delay: float = 0) -> None:
        self.replies: Iterator[ModelResponse] = iter(replies)
        self.delay = delay
        self.asked = 0

    async def get_response(self, *args: Any, **kwargs: Any) -> ModelResponse:
        self.asked += 1
        await asyncio.sleep(self.delay)
        return next(self.replies)

    def stream_response(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


def run_worker(
    source: Path, package: WorkPackage, model: Model, seconds: float | None = None
) -> tuple[BoxResult, str]:
    repo = source.parent / "work"
    return asyncio.run(worker.run_loop(package, model, source=source, repo=repo, seconds=seconds))


def test_a_fix_is_reported_as_a_patch_the_orchestrator_can_read(source: Path) -> None:
    model = Scripted(
        [
            reply(call("read_file", path="calc.py")),
            reply(call("write_file", path="calc.py", content=FIXED)),
            reply(call("run_tests", ids=[])),
            reply(say("done")),
        ]
    )
    result, failure = run_worker(source, package_for(source), model)
    assert (result.status, failure) == (BoxStatus.COMPLETED, "")
    assert "+    return xs[mid]" in result.patch and "tests/" not in result.patch
    assert result.test_patch == ""
    assert (result.tests.passed, result.tests.failed, result.tests.errors) == (2, 0, 0)
    assert (result.turns_used, result.tokens_used) == (4, 400)
    assert asyncio.run(check_protected_paths(result)) is False
    assert (source / "calc.py").read_text() == BROKEN  # the image's checkout is never edited


def test_edits_to_tests_are_listed_apart_from_the_patch(source: Path) -> None:
    extra = TESTS + "\ndef test_single():\n    assert median([5]) == 5\n"
    model = Scripted(
        [
            reply(call("write_file", path="tests/test_calc.py", content=extra)),
            reply(call("write_file", path="calc.py", content=FIXED)),
            reply(say("done")),
        ]
    )
    result, _ = run_worker(source, package_for(source), model)
    assert "tests/test_calc.py" in result.test_patch and "test_single" in result.test_patch
    assert "tests/" not in result.patch and "calc.py" in result.patch
    assert result.tests.passed == 3


def test_a_write_outside_the_file_scope_is_refused_and_not_made(source: Path) -> None:
    model = Scripted(
        [
            reply(call("write_file", path="other.py", content="x = 1\n")),
            reply(call("write_file", path=".git/hooks/pre-commit", content="x")),
            reply(call("read_file", path="../outside")),
            reply(say("done")),
        ]
    )
    result, _ = run_worker(source, package_for(source), model)
    assert result.status is BoxStatus.COMPLETED
    assert (result.patch, result.test_patch) == ("", "")
    assert not (source.parent / "work" / "other.py").exists()


def test_a_change_outside_the_scope_made_any_other_way_is_an_error_without_a_patch(
    source: Path,
) -> None:
    package = package_for(source)
    repo = source.parent / "work"

    async def scenario() -> BoxResult:
        await worker.copy_checkout(package, source, repo)
        (repo / "calc.py").write_text(FIXED)
        (repo / "sneaked.py").write_text("x = 1\n")  # for example, written by code a test ran
        counting = worker.CountingModel(Scripted([]), 1000)
        return await worker.build_result(package, repo, BoxStatus.COMPLETED, counting, 60)

    result = asyncio.run(scenario())
    assert (result.status, result.patch, result.test_patch) == (BoxStatus.ERROR, "", "")


def test_the_diff_is_against_the_ticket_commit_not_a_tag(source: Path) -> None:
    package = package_for(source)
    repo = source.parent / "work"

    async def scenario() -> BoxResult:
        await worker.copy_checkout(package, source, repo)
        (repo / "calc.py").write_text(FIXED)
        git(repo, "commit", "-qam", "agent commit")
        git(repo, "tag", "-f", "base")  # moved to hide the change from a diff against the tag
        counting = worker.CountingModel(Scripted([]), 1000)
        return await worker.build_result(package, repo, BoxStatus.COMPLETED, counting, 60)

    assert "+    return xs[mid]" in asyncio.run(scenario()).patch


def test_turns_are_capped(source: Path) -> None:
    model = Scripted(itertools.repeat(reply(call("list_files", directory="."))))
    result, _ = run_worker(source, package_for(source, max_turns=2), model)
    assert (result.status, result.turns_used) == (BoxStatus.BUDGET_EXHAUSTED, 2)


def test_tokens_are_capped_before_the_next_turn_starts(source: Path) -> None:
    model = Scripted(itertools.repeat(reply(call("list_files", directory="."))))
    result, _ = run_worker(source, package_for(source, max_tokens=250), model)
    assert (result.status, result.tokens_used, model.asked) == (BoxStatus.BUDGET_EXHAUSTED, 300, 3)


def test_a_dropped_tool_call_is_asked_again(source: Path) -> None:
    lost = reply(say('<tool_call>{"name": "run_tests"'))
    model = Scripted([lost, reply(call("list_files", directory=".")), reply(say("done"))])
    result, failure = run_worker(source, package_for(source), model)
    assert (result.status, failure) == (BoxStatus.COMPLETED, "")
    assert (result.turns_used, result.tokens_used) == (2, 300)  # the lost reply used tokens only


def test_a_tool_call_dropped_every_time_is_its_own_failure(source: Path) -> None:
    model = Scripted(itertools.repeat(reply(say('{"name": "write_file"'))))
    result, failure = run_worker(source, package_for(source), model)
    assert (result.status, failure) == (BoxStatus.ERROR, "LostToolCall")
    assert model.asked == worker.LOST_RETRIES + 1


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (reply(say("x"), output=worker.MAX_OUTPUT), "Truncated"),
        (reply(say("x"), tokens=0, output=0), "NoUsage"),
    ],
)
def test_a_reply_that_cannot_be_trusted_ends_the_run(
    source: Path, answer: ModelResponse, failure: str
) -> None:
    result, name = run_worker(source, package_for(source), Scripted([answer]))
    assert (result.status, name) == (BoxStatus.ERROR, failure)


def test_a_slow_model_times_out_with_a_result(source: Path) -> None:
    model = Scripted([reply(say("done"))], delay=5)
    result, _ = run_worker(source, package_for(source), model, seconds=0.4)
    assert result.status is BoxStatus.TIMED_OUT


def test_an_image_at_another_commit_is_an_error_with_a_result(source: Path) -> None:
    package = package_for(source)
    wrong = package.model_copy(
        update={"ticket": package.ticket.model_copy(update={"base_commit": "1" * 40})}
    )
    result, failure = run_worker(source, wrong, Scripted([]))
    assert (result.status, failure) == (BoxStatus.ERROR, "RuntimeError")
    assert (result.patch, result.test_patch) == ("", "")


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("calc.py", True),
        ("tests/test_new.py", True),
        ("other.py", False),
        ("src/calc.py", False),
        ("tests_extra/x.py", False),
    ],
)
def test_file_scope(path: str, allowed: bool) -> None:
    assert worker.in_scope(path, ("calc.py",)) is allowed


def test_paths_cannot_leave_the_repository(tmp_path: Path) -> None:
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    (repo / "link").symlink_to(tmp_path)
    for bad in ("../x", "/etc/passwd", ".git/config", "link/x"):
        with pytest.raises(ValueError, match="not a file in the repository"):
            worker.resolve(repo, bad)
    assert worker.resolve(repo, "a/b.py") == repo / "a" / "b.py"


def test_the_prompt_carries_the_spec_the_tests_the_scope_and_the_notes(source: Path) -> None:
    note = Learning(learning_id="l1", text="use pytest", provenance=Provenance.HUMAN)
    package = package_for(source).model_copy(update={"recall": RecallPackage(learnings=(note,))})
    prompt = worker.prompt_of(package)
    for part in ("median of an even", "tests/test_calc.py", "calc.py", "- use pytest"):
        assert part in prompt


def test_a_work_package_survives_the_json_a_box_is_given(source: Path) -> None:
    package = package_for(source)
    assert WorkPackage.model_validate_json(package.model_dump_json()) == package
