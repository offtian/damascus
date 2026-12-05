import asyncio
import base64
import json
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from agents import Agent, OpenAIResponsesModel, Runner, function_tool
from agents.tracing import get_trace_provider
from openai import AsyncOpenAI
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor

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
        else {"type": "function_call", "id": "f", "call_id": "c", "name": "ping", "arguments": "{}"}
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


def test_a_run_is_traced_only_locally_and_its_spans_reach_the_server() -> None:
    spans = tracing.start_tracing()
    try:
        provider: Any = get_trace_provider()
        names = [type(p).__name__ for p in provider._multi_processor._processors]
        assert names == ["OpenInferenceTracingProcessor"]

        with serve(model_reply) as url:
            client = AsyncOpenAI(base_url=url, api_key="test")
            model = OpenAIResponsesModel(model="m", openai_client=client)
            asyncio.run(Runner.run(Agent(name="dev", tools=[ping], model=model), "go"))

        finished = spans.get_finished_spans()
        by_kind = {(s.attributes or {})["openinference.span.kind"]: s for s in finished}
        assert {"AGENT", "LLM", "TOOL"} <= by_kind.keys()
        assert (by_kind["LLM"].attributes or {})["llm.token_count.total"] == 5
        assert (by_kind["TOOL"].attributes or {})["output.value"] == "pong"
        line = tracing.dump(spans)
        assert not spans.get_finished_spans()
    finally:
        OpenAIAgentsInstrumentor().uninstrument()

    received: list[tuple[dict[str, str], bytes]] = []

    def collect(headers: dict[str, str], body: bytes) -> bytes:
        received.append((headers, body))
        return b""

    with serve(collect) as url:
        assert tracing.upload(["a log line\n", line + "\n"], url, "7") == 1
    headers, body = received[0]
    assert headers["path"] == "/v1/traces"
    assert headers["X-Mlflow-Experiment-Id"] == "7"
    assert body == base64.b64decode(line.removeprefix(tracing.PREFIX))
