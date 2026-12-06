"""The dev worker: inside a box, edit a repository test-first and report what changed.

Runs in the agent environment the box image carries, apart from the repository's own, so the
repository's dependencies and its copy of this package never mix with the worker's:

    python -m damascus.worker MODEL WORK_PACKAGE_JSON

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
from collections.abc import AsyncIterator, Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from agents import (
    Agent,
    AgentHooks,
    AgentOutputSchemaBase,
    FunctionTool,
    Handoff,
    MaxTurnsExceeded,
    Model,
    ModelResponse,
    ModelSettings,
    ModelTracing,
    OpenAIResponsesModel,
    RunConfig,
    RunContextWrapper,
    Runner,
    Tool,
    TResponseInputItem,
    Usage,
    function_tool,
)
from openai import AsyncOpenAI
from openai.types.responses import ResponseStreamEvent
from openai.types.responses.response_prompt_param import ResponsePromptParam

from damascus import fixed, settings, tracing
from damascus.contracts import BoxResult, BoxStatus, TestReport, WorkPackage

INSTRUCTIONS = (
    "You are a careful software engineer working in a Python repository, test-first. Write a "
    "failing test for the behaviour in the spec, then change the code until it passes, running "
    "the tests as you go. Change only the allowed files; new tests go under tests/. Stop once "
    "the acceptance tests pass."
)

_RESULTS = re.compile(r"^(PASSED|FAILED|ERROR) ", re.MULTILINE)


class BudgetSpent(Exception):
    """The token budget is used up."""


class LostToolCall(Exception):
    """The model announced a tool call in prose and returned none, however often it was asked."""


class Truncated(Exception):
    """A reply reached the output cap, so its tool call may be cut off."""


class NoUsage(Exception):
    """The model reported no token usage, so the budget cannot be counted."""


class BudgetHooks(AgentHooks[Any]):
    """Stops the run once its token budget is spent, or when a reply cannot be trusted.

    It keeps the run's turns and the SDK's usage, so the result can report them even when the
    run ends on an exception. A turn is an accepted reply, the unit `max_turns` limits.
    """

    def __init__(self, max_tokens: int) -> None:
        self.max_tokens = max_tokens
        self.usage = Usage()
        self.turns = 0

    async def on_llm_start(
        self,
        context: RunContextWrapper[Any],
        agent: Agent[Any],
        system_prompt: str | None,
        input_items: list[TResponseInputItem],
    ) -> None:
        self.usage = context.usage
        if context.usage.total_tokens >= self.max_tokens:
            raise BudgetSpent

    async def on_llm_end(
        self, context: RunContextWrapper[Any], agent: Agent[Any], response: ModelResponse
    ) -> None:
        if not response.usage.total_tokens:
            raise NoUsage
        if response.usage.output_tokens >= settings.get().max_reply_tokens:
            raise Truncated
        self.turns += 1


class RetryLostCalls(Model):
    """The model, asked again when a reply announces a tool call but contains none.

    Ollama sometimes drops a call this way. A hook cannot replace a reply, so this wraps the
    model. The tokens of every discarded reply are added to the one returned, so the SDK's usage
    counts them.
    """

    def __init__(self, inner: Model) -> None:
        self.inner = inner

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> ModelResponse:
        names = [tool.name for tool in tools]
        discarded = Usage()
        for _ in range(settings.get().lost_call_retries + 1):
            response = await self.inner.get_response(
                system_instructions,
                input,
                model_settings,
                tools,
                output_schema,
                handoffs,
                tracing,
                previous_response_id=previous_response_id,
                conversation_id=conversation_id,
                prompt=prompt,
            )
            if not lost_call(response, names):
                response.usage.add(discarded)
                return response
            discarded.add(response.usage)
        raise LostToolCall

    def stream_response(  # pragma: no cover - the worker never streams
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> AsyncIterator[ResponseStreamEvent]:
        raise NotImplementedError


def lost_call(response: ModelResponse, tool_names: Sequence[str]) -> bool:
    """A reply with no tool call whose text announces one: Ollama can drop a call silently."""
    if any(item.type == "function_call" for item in response.output):
        return False
    text = "".join(
        part.text
        for item in response.output
        if item.type == "message"
        for part in item.content
        if part.type == "output_text"
    )
    return "<tool_call>" in text or any(f'"{name}"' in text for name in tool_names)


async def run(
    argv: Sequence[str],
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run a command and return its exit code and combined output; kill it if the wait ends."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:  # a timeout, or the whole run being cancelled
        process.kill()
        await process.wait()
        raise
    code = process.returncode if process.returncode is not None else -1
    return code, out.decode(errors="replace")


async def git(repo: Path, *args: str) -> str:
    # --no-replace-objects: a replace ref the agent wrote must not change what a diff shows
    code, out = await run(["git", "--no-replace-objects", *args], repo, 120)
    if code:
        raise RuntimeError(f"git {args[0]} failed: {out[-300:]}")
    return out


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


def resolve(repo: Path, path: str) -> Path:
    target = (repo / path).resolve()
    if not target.is_relative_to(repo) or ".git" in target.relative_to(repo).parts:
        raise ValueError(f"{path} is not a file in the repository")
    return target


def read_tools(repo: Path) -> list[FunctionTool]:
    """Tools that read the repository and change nothing, as the spec agent gets them."""

    @function_tool
    def read_file(path: str) -> str:
        """Read a file in the repository."""
        return resolve(repo, path).read_text()

    @function_tool
    async def list_files(directory: str) -> str:
        """List the files under a directory of the repository; use "." for all of it."""
        out = await git(
            repo, "ls-files", "--cached", "--others", "--exclude-standard", "--", directory
        )
        lines = out.splitlines()
        return "\n".join(lines[:200]) + (
            f"\n... {len(lines) - 200} more" if len(lines) > 200 else ""
        )

    @function_tool
    async def search(pattern: str) -> str:
        """Search the repository's files for a regular expression; returns file:line:text."""
        code, out = await run(["git", "grep", "-n", "-E", "-e", pattern], repo, 60)
        return (
            out[: settings.get().tool_output_chars]
            if code in (0, 1)
            else f"search failed: {out[-300:]}"
        )

    return [read_file, list_files, search]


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
    client = AsyncOpenAI(
        base_url=settings.get().relay_url, api_key=os.environ["DAMASCUS_RELAY_KEY"], timeout=600
    )
    model = OpenAIResponsesModel(model=model_name, openai_client=client)
    with tracing.traced_run(tracer, "dev-worker", prompt_of(package)) as span:
        result, failure = await run_loop(package, model)
        tags = {"model": model_name, "status": result.status, "failure": failure or "none"}
        tracing.record_outcome(span, result.status, tags)
    print("RESULT " + result.model_dump_json(), flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
