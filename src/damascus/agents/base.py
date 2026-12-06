"""What every agent in a box shares: the budget, the model wrapper, tools that only read, and the
loop that runs an agent until it submits an answer.

An agent is one module here that builds an Agents SDK `Agent` and runs it in a box on the relay:
`dev` edits a repository, `reviewer` judges a patch and `spec` drafts a spec. Each is started as
`python -P -m damascus.agents.NAME MODEL REQUEST` in the box image's agent environment.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Sequence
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

from damascus import settings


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


async def run_until_submitted(
    agent: Agent[Any],
    prompt: str,
    submitted: Sequence[object],
    *,
    max_turns: int,
    seconds: float,
    reminders: int,
    reminder: str,
) -> None:
    """Run the agent until `submitted` has an answer, the budget or turns run out, or time does.

    A model that answers in prose is reminded how to finish, up to `reminders` times. The caller
    decides what an empty `submitted` means.
    """
    async with asyncio.timeout(seconds):
        try:
            history: str | list[Any] = prompt
            for _ in range(1 + reminders):
                result = await Runner.run(agent, history, max_turns=max_turns)
                if submitted:
                    break
                history = [*result.to_input_list(), {"role": "user", "content": reminder}]
        except (MaxTurnsExceeded, BudgetSpent):
            pass


def relay_client() -> AsyncOpenAI:
    """The client a box's agent uses: the relay, with the key the orchestrator minted."""
    return AsyncOpenAI(
        base_url=settings.get().relay_url, api_key=os.environ["DAMASCUS_RELAY_KEY"], timeout=600
    )
