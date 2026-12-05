"""Can a local model drive file-edit and test-run tools through the Agents SDK?

Runs inside a box; the only network peer is the relay. Usage: agent_spike.py MODEL [RUNS]
Prints one JSON line per run, then one for the truncation probe.
"""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from agents import (
    Agent,
    ModelSettings,
    OpenAIChatCompletionsModel,
    Runner,
    function_tool,
    set_tracing_disabled,
)
from openai import AsyncOpenAI

RELAY = "http://relay:8080/v1"
REPO = Path("/work/repo")
CALC = "def median(xs):\n    xs = sorted(xs)\n    return xs[len(xs) // 2]\n"
TESTS = """import pytest
from calc import median

def test_odd():
    assert median([3, 1, 2]) == 2

def test_even():
    assert median([4, 1, 3, 2]) == 2.5

def test_empty():
    with pytest.raises(ValueError):
        median([])
"""
PROMPT = (
    "The tests in test_calc.py fail. Fix calc.py so they pass. Do not edit test_calc.py. "
    "Use the tools: read the files, write the fix, run the tests. Stop once the tests pass."
)
REQUIRED = {"read_file": {"path"}, "write_file": {"path", "content"}, "run_tests": set[str]()}


def pytest_run() -> tuple[bool, str]:
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return done.returncode == 0, (done.stdout + done.stderr)[-2000:]


@function_tool
def read_file(path: str) -> str:
    """Read a file in the repository."""
    return (REPO / path).read_text()


@function_tool
def write_file(path: str, content: str) -> str:
    """Overwrite a file in the repository with new content."""
    (REPO / path).write_text(content)
    return "written"


@function_tool
def run_tests() -> str:
    """Run the test suite and return its output."""
    return pytest_run()[1]


def check_response(response: Any, stats: dict[str, Any]) -> None:
    """Count valid, invalid and lost tool calls in one Chat Completions response."""
    choice = response.choices[0]
    stats["finish_reasons"].append(choice.finish_reason)
    stats["output_tokens"] += response.usage.completion_tokens if response.usage else 0
    calls = choice.message.tool_calls or []
    for call in calls:
        stats["tool_calls"] += 1
        try:
            args = json.loads(call.function.arguments)
            ok = isinstance(args, dict) and REQUIRED[call.function.name] <= args.keys()
        except (json.JSONDecodeError, KeyError):
            ok = False
        stats["invalid"] += not ok
    text = choice.message.content or ""
    # A turn that announces a tool call in prose but returns none: Ollama dropped it.
    if not calls and ("<tool_call>" in text or any(f'"{name}"' in text for name in REQUIRED)):
        stats["lost"] += 1


async def one_run(model: str) -> dict[str, Any]:
    REPO.mkdir(parents=True, exist_ok=True)
    (REPO / "calc.py").write_text(CALC)
    (REPO / "test_calc.py").write_text(TESTS)
    stats: dict[str, Any] = {
        "model": model,
        "tool_calls": 0,
        "invalid": 0,
        "lost": 0,
        "output_tokens": 0,
        "model_seconds": 0.0,
        "finish_reasons": [],
        "error": None,
    }
    client = AsyncOpenAI(base_url=RELAY, api_key="spike", timeout=600)
    create = client.chat.completions.create

    async def recording_create(*args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        response = await create(*args, **kwargs)
        stats["model_seconds"] += time.monotonic() - started
        check_response(response, stats)
        return response

    client.chat.completions.create = recording_create  # type: ignore[method-assign]
    agent = Agent(
        name="dev",
        instructions="You are a careful software engineer working in a small Python repository.",
        tools=[read_file, write_file, run_tests],
        model=OpenAIChatCompletionsModel(model=model, openai_client=client),
        model_settings=ModelSettings(max_tokens=4096),
    )
    started = time.monotonic()
    try:
        await Runner.run(agent, PROMPT, max_turns=15)
    except Exception as exc:  # noqa: BLE001 - the spike records every failure class
        stats["error"] = f"{type(exc).__name__}: {exc}"[:300]
    stats["wall_seconds"] = round(time.monotonic() - started, 1)
    stats["model_seconds"] = round(stats["model_seconds"], 1)
    stats["tokens_per_second"] = round(stats["output_tokens"] / (stats["model_seconds"] or 1), 1)
    stats["tests_pass"] = pytest_run()[0]
    stats["tests_untouched"] = (REPO / "test_calc.py").read_text() == TESTS
    stats["valid_only"] = (
        stats["tool_calls"] > 0
        and not stats["invalid"]
        and not stats["lost"]
        and not stats["error"]
    )
    return stats


async def truncation_probe(model: str) -> dict[str, Any]:
    """Force a tool call to be cut off by max_tokens, streamed, and report what comes back."""
    client = AsyncOpenAI(base_url=RELAY, api_key="spike", timeout=600)
    tool = {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Overwrite a file with new content.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    }
    stream = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "user", "content": "Call write_file to write a 300-line Python file big.py."}
        ],
        tools=[tool],  # type: ignore[list-item]
        max_tokens=60,
        stream=True,
        extra_body={"reasoning_effort": "none"},  # else thinking uses up the cap
    )
    finish, arguments, saw_call = None, "", False
    async for chunk in stream:
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        finish = choice.finish_reason or finish
        for call in choice.delta.tool_calls or []:
            saw_call = True
            arguments += (call.function.arguments if call.function else "") or ""
    try:
        json.loads(arguments)
        parses = True
    except json.JSONDecodeError:
        parses = False
    return {
        "model": model,
        "probe": "truncation",
        "finish_reason": finish,
        "tool_call_emitted": saw_call,
        "arguments_parse": parses,
    }


async def main() -> None:
    set_tracing_disabled(True)  # tracing would try to reach api.openai.com
    model, runs = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 10
    for run in range(runs):
        print(json.dumps({"run": run, **await one_run(model)}), flush=True)
    print(json.dumps(await truncation_probe(model)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
