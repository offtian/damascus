import asyncio
import base64
import io
import json
import sys
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from agents import Agent, OpenAIResponsesModel, Runner, function_tool
from agents.tracing import get_trace_provider
from openai import AsyncOpenAI
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span

from damascus import tracing

Reply = Callable[[dict[str, str], bytes], bytes]


@contextmanager
def serve(reply: Reply) -> Generator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            out = reply({"path": self.path, **dict(self.headers)}, body)
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, format: str, *args: object) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def model_reply(_: dict[str, str], body: bytes) -> bytes:
    """Call the tool once, then finish."""
    done = json.loads(body)["input"][-1].get("type") == "function_call_output"
    item: dict[str, object] = (
        {
            "type": "message",
            "id": "m",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "done", "annotations": []}],
        }
        if done
        else {
            "type": "function_call",
            "id": "f",
            "call_id": "c",
            "name": "ping",
            "arguments": "{}",
        }
    )
    usage = {
        "input_tokens": 3,
        "output_tokens": 2,
        "total_tokens": 5,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }
    response: dict[str, object] = {
        "id": "r",
        "object": "response",
        "created_at": 0,
        "model": "m",
        "status": "completed",
        "instructions": "be brief",
        "output": [item],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": usage,
    }
    return json.dumps(response).encode()


@function_tool
def ping() -> str:
    """Ping."""
    return "pong"


def decode(line: str) -> Span:
    request = ExportTraceServiceRequest()
    request.ParseFromString(base64.b64decode(line.removeprefix(tracing.PREFIX)))
    return request.resource_spans[0].scope_spans[0].spans[0]


def attributes(span: Span) -> dict[str, str | int]:
    return {a.key: a.value.string_value or a.value.int_value for a in span.attributes}


def test_a_run_is_traced_only_locally_and_its_spans_reach_the_server() -> None:
    out = io.StringIO()
    tracer = tracing.start_tracing(out)
    try:
        provider: Any = get_trace_provider()
        names = [type(p).__name__ for p in provider._multi_processor._processors]
        assert names == ["OpenInferenceTracingProcessor"]

        with serve(model_reply) as url:
            client = AsyncOpenAI(base_url=url, api_key="test")
            model = OpenAIResponsesModel(model="m", openai_client=client)
            agent = Agent(name="dev", tools=[ping], model=model)
            with tracing.traced_run(tracer, "task", "go") as run:
                asyncio.run(Runner.run(agent, "go"))
                # Spans are already out before the run is over.
                assert out.getvalue().count(tracing.PREFIX) >= 4
                tracing.record_outcome(run, "done", {"failure": "none", "tests_pass": True})
    finally:
        OpenAIAgentsInstrumentor().uninstrument()

    lines = out.getvalue().splitlines()
    spans = [decode(line) for line in lines]
    by_kind = {attributes(s)["openinference.span.kind"]: attributes(s) for s in spans}
    assert by_kind["LLM"]["llm.token_count.total"] == 5
    # The last model call: the conversation so far in, and only the reply out.
    asked = json.loads(str(by_kind["LLM"]["input.value"]))["messages"]
    assert [message["role"] for message in asked] == ["system", "user", "assistant", "tool"]
    assert asked[2]["tool_calls"][0]["function"]["name"] == "ping"
    replied = json.loads(str(by_kind["LLM"]["output.value"]))["choices"]
    assert [choice["message"] for choice in replied] == [{"role": "assistant", "content": "done"}]
    assert by_kind["TOOL"]["output.value"] == "pong"
    assert not [key for key in by_kind["LLM"] if key.startswith("llm.input_messages")]
    root = spans[-1]
    assert not root.parent_span_id
    assert {s.trace_id for s in spans} == {root.trace_id}
    assert attributes(root)["input.value"] == "go"
    assert attributes(root)["output.value"] == "done"
    assert attributes(root)["mlflow.traceTag.tests_pass"] == "True"

    received: list[tuple[dict[str, str], bytes]] = []

    def collect(headers: dict[str, str], body: bytes) -> bytes:
        received.append((headers, body))
        return b""

    cut_off = lines[0][:-3]
    with serve(collect) as url:
        assert tracing.upload(["a log line\n", lines[0] + "\n", cut_off], url, "7") == (1, 1)
    headers, body = received[0]
    assert headers["path"] == "/v1/traces"
    assert headers["X-Mlflow-Experiment-Id"] == "7"
    assert body == base64.b64decode(lines[0].removeprefix(tracing.PREFIX))


def test_a_run_is_loaded_as_it_prints_and_keeps_what_cannot_be_loaded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    span = tracing.PREFIX + base64.b64encode(b"span").decode()
    script = f"print('hello'); print({span!r}); raise SystemExit(3)"
    command = ["--", sys.executable, "-c", script]
    received: list[bytes] = []

    def collect(_: dict[str, str], body: bytes) -> bytes:
        received.append(body)
        return b""

    with serve(collect) as url:
        assert tracing.main(["--server", url, *command]) == 3  # the run's own exit code
    assert received == [b"span"]
    assert capsys.readouterr().out == "hello\n"

    assert tracing.main(["--server", url, *command]) == 3  # the server is gone now
    kept = Path(capsys.readouterr().err.split("< ")[-1].strip())
    assert kept.read_text() == span + "\n"
    kept.unlink()


def test_multi_line_tool_text_keeps_its_lines() -> None:
    text = "a\n```\nb\n"
    assert tracing._fenced(text) == "````\na\n```\nb\n````"  # pyright: ignore[reportPrivateUsage]
    assert tracing._fenced("written") == "written"  # pyright: ignore[reportPrivateUsage]


def test_reasoning_is_kept_apart_from_the_reply() -> None:
    items: list[dict[str, Any]] = [
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": "think"}]},
        {"type": "message", "role": "assistant", "content": [{"text": "say"}]},
    ]
    assert tracing._messages(items) == [  # pyright: ignore[reportPrivateUsage]
        {"role": "assistant", "content": "say", "reasoning": "think"}
    ]
