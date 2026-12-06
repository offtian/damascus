"""Can a local model drive file-edit and test-run tools through the Agents SDK?

Runs inside a box; the only network peer is the relay. Usage: agent_spike.py MODEL [RUNS]
Prints trace lines as spans end, a JSON line per run, then one for the truncation probe.
"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from agents import (
    Agent,
    ModelSettings,
    OpenAIResponsesModel,
    RunConfig,
    Runner,
    function_tool,
)
from openai import AsyncOpenAI
from opentelemetry.trace import StatusCode, Tracer
from sample import PROMPT, TESTS, write_repo

from damascus import tracing

RELAY = "http://relay:8080/v1"
REPO = Path("/work/repo")
MAX_TOKENS = 4096
TEMPERATURE = 0.2  # set here, because the default each model ships with differs (qwen3.6: 1.0)
INSTRUCTIONS = "You are a careful software engineer working in a small Python repository."
PROMPT_VERSION = hashlib.sha256(f"{INSTRUCTIONS}\n{PROMPT}".encode()).hexdigest()[:12]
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


def is_truncated(response: Any, cap: int) -> bool:
    """Ollama reports a cut-off response as completed, so the token count is the only sign."""
    used = response.usage.output_tokens if response.usage else 0
    return response.status == "incomplete" or used >= cap


def check_response(response: Any, stats: dict[str, Any]) -> None:
    """Count valid, invalid, lost and truncated tool calls in one response."""
    stats["output_tokens"] += response.usage.output_tokens if response.usage else 0
    stats["truncated"] += is_truncated(response, MAX_TOKENS)
    calls = [item for item in response.output if item.type == "function_call"]
    for call in calls:
        stats["tool_calls"] += 1
        try:
            args = json.loads(call.arguments)
            ok = isinstance(args, dict) and REQUIRED[call.name] <= args.keys()
        except (json.JSONDecodeError, KeyError):
            ok = False
        stats["invalid"] += not ok
    text = response.output_text
    if not stats["tool_calls"]:
        stats["no_call_text"] = text[-300:]
    # A turn that announces a tool call in prose but returns none: Ollama dropped it.
    if not calls and ("<tool_call>" in text or any(f'"{name}"' in text for name in REQUIRED)):
        stats["lost"] += 1
        stats["lost_text"] = text[-300:]


def failure_of(stats: dict[str, Any]) -> str:
    """Why a run did not count, most specific cause first; "none" if it did."""
    causes = {
        "error": stats["error"],
        "truncated": stats["truncated"],
        "lost_tool_call": stats["lost"],
        "invalid_tool_call": stats["invalid"],
        "no_tool_call": not stats["tool_calls"],
        "tests_failed": not stats["tests_pass"],
        "tests_edited": not stats["tests_untouched"],
    }
    return next((name for name, hit in causes.items() if hit), "none")


async def one_run(model: str, tracer: Tracer) -> dict[str, Any]:
    write_repo(REPO)
    stats: dict[str, Any] = {
        "model": model,
        "tool_calls": 0,
        "invalid": 0,
        "lost": 0,
        "output_tokens": 0,
        "model_seconds": 0.0,
        "truncated": 0,
        "error": None,
    }
    client = AsyncOpenAI(base_url=RELAY, api_key=os.environ["DAMASCUS_RELAY_KEY"], timeout=600)
    create = client.responses.create

    async def recording_create(*args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        response = await create(*args, **kwargs)
        stats["model_seconds"] += time.monotonic() - started
        check_response(response, stats)
        return response

    client.responses.create = recording_create  # type: ignore[method-assign]
    agent = Agent(
        name="dev",
        instructions=INSTRUCTIONS,
        tools=[read_file, write_file, run_tests],
        model=OpenAIResponsesModel(model=model, openai_client=client),
        model_settings=ModelSettings(max_tokens=MAX_TOKENS, temperature=TEMPERATURE),
    )
    with tracing.traced_run(tracer, "fix-sample-repo", PROMPT) as span:
        answer = ""
        started = time.monotonic()
        try:
            config = RunConfig(workflow_name="sdk-run")
            result = await Runner.run(agent, PROMPT, max_turns=15, run_config=config)
            answer = str(result.final_output)
        except Exception as exc:  # noqa: BLE001 - the spike records every failure class
            stats["error"] = f"{type(exc).__name__}: {exc}"[:300]
            span.record_exception(exc)
            span.set_status(StatusCode.ERROR, stats["error"])
        stats["wall_seconds"] = round(time.monotonic() - started, 1)
        stats["model_seconds"] = round(stats["model_seconds"], 1)
        stats["tokens_per_second"] = round(
            stats["output_tokens"] / (stats["model_seconds"] or 1), 1
        )
        stats["tests_pass"] = pytest_run()[0]
        stats["tests_untouched"] = (REPO / "test_calc.py").read_text() == TESTS
        stats["valid_only"] = (
            stats["tool_calls"] > 0
            and not stats["invalid"]
            and not stats["lost"]
            and not stats["error"]
        )
        stats["failure"] = failure_of(stats)
        tags = {
            key: stats[key] for key in ("model", "failure", "tests_pass", "valid_only", "truncated")
        }
        tags["run_id"] = uuid.uuid4().hex[:12]
        tags["prompt_version"] = PROMPT_VERSION
        tags["temperature"] = TEMPERATURE
        tags["max_output_tokens"] = MAX_TOKENS
        tags["commit"] = os.environ.get("DAMASCUS_COMMIT", "unknown")
        digests = os.environ.get("DAMASCUS_MODEL_DIGESTS", "").split(",")
        tags["model_digest"] = dict(d.split("=", 1) for d in digests if d).get(model, "unknown")
        tracing.record_outcome(span, answer, tags)
    return stats


async def truncation_probe(model: str) -> dict[str, Any]:
    """Force a tool call to be cut off by the output cap, streamed, and report what comes back."""
    client = AsyncOpenAI(base_url=RELAY, api_key=os.environ["DAMASCUS_RELAY_KEY"], timeout=600)
    cap = 60
    stream = await client.responses.create(
        model=model,
        input="Call write_file to write a 300-line Python file big.py.",
        tools=[
            {
                "type": "function",
                "name": "write_file",
                "description": "Overwrite a file with new content.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"],
                },
                "strict": False,
            }
        ],
        max_output_tokens=cap,
        stream=True,
        extra_body={"reasoning": {"effort": "none"}},  # else thinking uses up the cap
    )
    final: Any = None
    async for event in stream:
        if event.type in ("response.completed", "response.incomplete", "response.failed"):
            final = event.response
    calls = [item for item in final.output if item.type == "function_call"]
    try:
        parses = all(isinstance(json.loads(call.arguments), dict) for call in calls)
    except json.JSONDecodeError:
        parses = False
    return {
        "model": model,
        "probe": "truncation",
        "status": final.status,
        "incomplete_details": str(final.incomplete_details),
        "output_tokens": final.usage.output_tokens if final.usage else None,
        "tool_call_emitted": bool(calls),
        "arguments_parse": parses if calls else None,
        "detected": is_truncated(final, cap),
    }


async def main() -> None:
    tracer = tracing.start_tracing()  # also stops the SDK sending traces to api.openai.com
    model, runs = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 10
    for run in range(runs):
        print(json.dumps({"run": run, **await one_run(model, tracer)}), flush=True)
    print(json.dumps(await truncation_probe(model)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
