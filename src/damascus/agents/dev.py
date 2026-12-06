"""The dev worker: inside a box, edit a repository test-first and report what changed.

Runs in the agent environment the box image carries, apart from the repository's own, so the
repository's dependencies and its copy of this package never mix with the worker's:

    python -m damascus.agents.dev MODEL WORK_PACKAGE_JSON

The image's root is read-only, so the worker copies the checkout to a writable folder and works
there. Spans are printed as they end (see tracing), then one last line, `RESULT <BoxResult json>`,
which the orchestrator reads from the box's log: the last such line counts, because code the agent
runs could print another.

Every way the run can end produces exactly one BoxResult, built from git and pytest as the worker
runs them, never from what the model says. The diff is taken against the ticket's commit, not a
tag the agent could move. A change outside the ticket's file scope, wherever it came from, turns
the run into an ERROR with no patch.
"""

import asyncio
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import Path

from agents import (
    Agent,
    FunctionTool,
    MaxTurnsExceeded,
    Model,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
    function_tool,
)

from damascus import fixed, settings, tracing
from damascus.agents.base import (
    BudgetHooks,
    BudgetSpent,
    RetryLostCalls,
    git,
    read_tools,
    relay_client,
    resolve,
    run,
)
from damascus.contracts import BoxResult, BoxStatus, TestReport, WorkPackage

INSTRUCTIONS = (
    "You are a careful software engineer working in a Python repository, test-first. Write a "
    "failing test for the behaviour in the spec, then change the code until it passes, running "
    "the tests as you go. Change only the allowed files; new tests go under tests/. Stop once "
    "the acceptance tests pass."
)

_RESULTS = re.compile(r"^(PASSED|FAILED|ERROR) ", re.MULTILINE)


def env_for_tests(repo: Path) -> dict[str, str]:
    """The repository's tests see the copy being edited, not this worker's own packages."""
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONDONTWRITEBYTECODE"] = (
        "1"  # bytecode files would show up as changes outside the scope
    )
    if (repo / "src").is_dir():
        env["PYTHONPATH"] = str(repo / "src")
    return env


def in_scope(path: str, file_scope: Sequence[str]) -> bool:
    """Tests may always change; any other file must match a glob in the ticket's file scope."""
    return path.startswith(f"{fixed.TESTS_DIR}/") or any(
        fnmatchcase(path, glob) for glob in file_scope
    )


def make_tools(repo: Path, package: WorkPackage) -> list[FunctionTool]:
    scope = package.ticket.file_scope

    @function_tool
    def write_file(path: str, content: str) -> str:
        """Overwrite or create a file in the repository, if it is one you may change."""
        target = resolve(repo, path)
        relative = target.relative_to(repo).as_posix()
        if not in_scope(relative, scope):
            raise ValueError(f"{relative} is outside the files you may change: {', '.join(scope)}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return "written"

    @function_tool
    async def run_tests(ids: list[str]) -> str:
        """Run pytest on the given test ids; an empty list runs the whole suite."""
        _, out = await run(
            [*fixed.PYTEST_COMMAND, "-p", "no:cacheprovider", "-q", *ids],
            repo,
            settings.get().test_tool_seconds,
            env_for_tests(repo),
        )
        return out[-settings.get().tool_output_chars :]

    read_file, list_files, search = read_tools(repo)
    return [read_file, write_file, list_files, search, run_tests]


def prompt_of(package: WorkPackage) -> str:
    ticket = package.ticket
    parts = [f"Spec:\n{ticket.spec}"]
    if ticket.acceptance_tests:
        parts.append("Acceptance tests:\n" + "\n".join(f"- {t}" for t in ticket.acceptance_tests))
    parts.append("Files you may change: " + ", ".join(ticket.file_scope))
    if package.recall.learnings:
        parts.append(
            "Notes from earlier work:\n"
            + "\n".join(f"- {learning.text}" for learning in package.recall.learnings)
        )
    if package.send_backs:
        parts.append(
            "Earlier attempts at this spec were sent back, so start again from this checkout and "
            "make sure the acceptance tests pass and the patch meets the spec. Outcomes, oldest "
            "first:\n"
            + "\n".join(
                f"- reviewer {sent.review.value}, tests {sent.gate_tests.value}"
                for sent in package.send_backs
            )
        )
    return "\n\n".join(parts)


async def copy_checkout(package: WorkPackage, source: Path, repo: Path) -> None:
    """Copy the checkout to a writable place, after checking it is the commit the ticket names."""
    shutil.copytree(source, repo, symlinks=True)
    head = (await git(repo, "rev-parse", "HEAD")).strip()
    if head != package.ticket.base_commit:
        raise RuntimeError(f"the image holds {head}, not {package.ticket.base_commit}")


async def count_tests(package: WorkPackage, repo: Path, timeout: float) -> TestReport:
    ids = list(package.ticket.acceptance_tests)  # the whole suite when the ticket names none
    try:
        _, out = await run(
            [*fixed.PYTEST_COMMAND, "-p", "no:cacheprovider", "-q", "-rA", *ids],
            repo,
            timeout,
            env_for_tests(repo),
        )
    except TimeoutError:
        return TestReport(passed=0, failed=0, errors=0)
    counts = Counter(_RESULTS.findall(out))
    return TestReport(passed=counts["PASSED"], failed=counts["FAILED"], errors=counts["ERROR"])


async def build_result(
    package: WorkPackage,
    repo: Path,
    status: BoxStatus,
    turns: int,
    tokens: int,
    test_seconds: float,
) -> BoxResult:
    """The result, from the repository as it now stands."""
    ticket = package.ticket
    await git(repo, "add", "-A")
    names = await git(
        repo, "diff", "--cached", "--name-only", "-z", "--no-renames", ticket.base_commit
    )
    changed = [name for name in names.split("\0") if name]
    diff = ("diff", "--cached", "--binary", "--no-renames", ticket.base_commit, "--")
    if all(in_scope(name, ticket.file_scope) for name in changed):
        patch = await git(repo, *diff, ".", f":(exclude){fixed.TESTS_DIR}")
        test_patch = await git(repo, *diff, fixed.TESTS_DIR)
        report = await count_tests(package, repo, test_seconds)
    else:
        status, patch, test_patch = BoxStatus.ERROR, "", ""
        report = TestReport(passed=0, failed=0, errors=0)
    return BoxResult(
        ticket_id=ticket.ticket_id,
        spec_revision=ticket.spec_revision,
        status=status,
        patch=patch,
        test_patch=test_patch,
        tests=report,
        turns_used=turns,
        tokens_used=tokens,
    )


async def run_loop(
    package: WorkPackage,
    model: Model,
    *,
    source: Path = fixed.SOURCE_REPO,
    repo: Path = fixed.DEV_REPO,
    seconds: float | None = None,
) -> tuple[BoxResult, str]:
    """Run the loop to the end of its budget; return the result and the failure class, if any."""
    budget = package.budget
    total = seconds if seconds is not None else budget.max_minutes * 60
    loop_seconds = max(total - settings.get().test_reserve_seconds, total / 2)
    hooks = BudgetHooks(budget.max_tokens)
    status, failure = BoxStatus.COMPLETED, ""
    try:
        await copy_checkout(package, source, repo)
        agent = Agent(
            name="dev",
            instructions=INSTRUCTIONS,
            tools=list(make_tools(repo, package)),
            model=RetryLostCalls(model),
            model_settings=ModelSettings(
                max_tokens=settings.get().max_reply_tokens, temperature=settings.get().temperature
            ),
            hooks=hooks,
        )
        async with asyncio.timeout(loop_seconds):
            await Runner.run(
                agent,
                prompt_of(package),
                max_turns=budget.max_turns,
                run_config=RunConfig(workflow_name="dev-worker"),
            )
    except (MaxTurnsExceeded, BudgetSpent):
        status = BoxStatus.BUDGET_EXHAUSTED
    except TimeoutError:
        status = BoxStatus.TIMED_OUT
    except Exception as exc:
        status, failure = BoxStatus.ERROR, type(exc).__name__
    try:
        return await build_result(
            package, repo, status, hooks.turns, hooks.usage.total_tokens, total - loop_seconds
        ), failure
    except Exception as exc:
        ticket = package.ticket
        empty = BoxResult(
            ticket_id=ticket.ticket_id,
            spec_revision=ticket.spec_revision,
            status=BoxStatus.ERROR,
            patch="",
            test_patch="",
            tests=TestReport(passed=0, failed=0, errors=0),
            turns_used=hooks.turns,
            tokens_used=hooks.usage.total_tokens,
        )
        return empty, failure or type(exc).__name__


async def main(argv: Sequence[str]) -> None:
    model_name, raw = argv
    package = WorkPackage.model_validate_json(raw)
    tracer = tracing.start_tracing()  # also stops the SDK sending traces to api.openai.com
    model = OpenAIResponsesModel(model=model_name, openai_client=relay_client())
    with tracing.traced_run(tracer, "dev-worker", prompt_of(package)) as span:
        result, failure = await run_loop(package, model)
        tags = {"model": model_name, "status": result.status, "failure": failure or "none"}
        tracing.record_outcome(span, result.status, tags)
    print("RESULT " + result.model_dump_json(), flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
