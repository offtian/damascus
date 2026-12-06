"""Trace agent runs with OpenInference and load them into a local MLflow server.

A box can reach only the model relay, so each span leaves as one line of text on stdout as soon
as it ends; a box that dies mid-run still leaves what it had done. On the Mac,
``python -m damascus.tracing -- <command that runs a box>`` posts those lines to MLflow's OTLP
endpoint as they arrive and passes the rest of the output through. Lines it cannot load are kept
in a file, which ``python -m damascus.tracing < file`` loads later.

MLflow is a debugging view. It holds prompts and tool output as they were, unscanned, and
nothing reads decisions from it.
"""

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO, cast

from openinference.instrumentation import TraceConfig
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Span, Tracer

PREFIX = "OTLP "


def _text(parts: object) -> str:
    """The text of a content value: a string, or a list of parts holding text."""
    if isinstance(parts, list):
        return "".join(str(part.get("text", "")) for part in cast("list[dict[str, Any]]", parts))
    return str(parts or "")


def _messages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Responses conversation items as chat messages, the shape MLflow draws as a conversation.

    The reasoning, text and tool calls of one model reply become one assistant message.
    """
    messages: list[dict[str, Any]] = []
    reply: dict[str, Any] | None = None
    for item in items:
        kind = item.get("type")
        if kind == "function_call_output":
            reply = None
            messages.append(
                {"role": "tool", "tool_call_id": item["call_id"], "content": str(item["output"])}
            )
            continue
        if item.get("role") not in (None, "assistant"):
            reply = None
            messages.append({"role": item["role"], "content": _text(item.get("content"))})
            continue
        if reply is None:
            reply = {"role": "assistant", "content": ""}
            messages.append(reply)
        if kind == "function_call":
            function = {"name": item["name"], "arguments": item["arguments"]}
            call = {"id": item["call_id"], "type": "function", "function": function}
            reply.setdefault("tool_calls", []).append(call)
            continue
        # MLflow folds reasoning away in its own box when it has its own field.
        field = "reasoning" if kind == "reasoning" else "content"
        text = _text(item.get("summary" if kind == "reasoning" else "content"))
        reply[field] = "\n\n".join(part for part in (reply.get(field), text) if part)
    return messages


def _readable(span: ReadableSpan) -> ReadableSpan:
    """A span as MLflow can draw it; for a model span, as a conversation.

    The instrumentor records the whole response object as the output, which buries the reply among
    tool schemas and empty fields. Here the input is the conversation, starting with the
    instructions, the output is the reply alone, and tools and settings get their own attributes.
    """
    attributes = dict(span.attributes or {})
    if attributes.get("openinference.span.kind") == "TOOL":
        return _tool(span, attributes)
    if attributes.get("openinference.span.kind") != "LLM":
        return span
    try:
        response: dict[str, Any] = json.loads(str(attributes["output.value"]))
        output = _messages(response["output"])
        asked = str(attributes["input.value"])
        items: list[dict[str, Any]] = (
            json.loads(asked)
            if attributes.get("input.mime_type") == "application/json"
            else [{"role": "user", "content": asked}]
        )
        instructions = response.get("instructions")
        system = [{"role": "system", "content": instructions}] if instructions else []
        conversation = system + _messages(items)
        choices = [{"index": index, "message": message} for index, message in enumerate(output)]
        declared: list[dict[str, Any]] = response.get("tools") or []
        tools = [
            {
                "type": "function",
                "function": {
                    key: tool[key] for key in ("name", "description", "parameters") if key in tool
                },
            }
            for tool in declared
        ]
    except (AttributeError, KeyError, TypeError, ValueError):
        return span  # not a Responses reply; leave what was recorded
    settings = ("temperature", "top_p", "max_output_tokens", "status")
    attributes.update(
        {
            "input.value": json.dumps({"messages": conversation}),
            "input.mime_type": "application/json",
            "output.value": json.dumps({"choices": choices}),
            "output.mime_type": "application/json",
            "mlflow.message.format": "openai",
            "mlflow.chat.tools": json.dumps(tools),
            "llm.invocation_parameters": json.dumps(
                {key: response[key] for key in settings if response.get(key) is not None}
            ),
        }
    )
    return _with(span, attributes)


def _fenced(value: object) -> object:
    """Text with line breaks as a code block: MLflow draws strings as Markdown, which would run
    the lines of a file together."""
    if not isinstance(value, str) or "\n" not in value.strip():
        return value
    fence = "```"
    while fence in value:
        fence += "`"
    body = value.rstrip("\n")
    return f"{fence}\n{body}\n{fence}"


def _tool(span: ReadableSpan, attributes: dict[str, Any]) -> ReadableSpan:
    """A tool span whose file contents and command output keep their lines in the viewer."""
    if attributes.get("input.mime_type") == "application/json":
        try:
            arguments: dict[str, Any] = json.loads(str(attributes["input.value"]))
            attributes["input.value"] = json.dumps(
                {key: _fenced(value) for key, value in arguments.items()}
            )
        except (KeyError, ValueError, AttributeError):
            pass  # not an object of arguments; leave what was recorded
    if "output.value" in attributes:
        attributes["output.value"] = _fenced(attributes["output.value"])
    return _with(span, attributes)


def _with(span: ReadableSpan, attributes: dict[str, Any]) -> ReadableSpan:
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=span.events,
        links=span.links,
        kind=span.kind,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class _LineExporter(SpanExporter):
    def __init__(self, out: TextIO) -> None:
        self._out = out

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        payload = encode_spans([_readable(span) for span in spans]).SerializeToString()
        self._out.write(f"{PREFIX}{base64.b64encode(payload).decode()}\n")
        self._out.flush()
        return SpanExportResult.SUCCESS


def start_tracing(out: TextIO | None = None) -> Tracer:
    """Write every Agents SDK span to ``out`` (stdout) as it ends. Call once, before any run."""
    service = os.environ.get("OTEL_SERVICE_NAME", "damascus-box")
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(SimpleSpanProcessor(_LineExporter(out or sys.stdout)))
    # Exclusive: replaces the SDK's own processor, so nothing is sent to OpenAI.
    # The hidden attributes repeat what the span's input and output values already hold.
    OpenAIAgentsInstrumentor().instrument(
        tracer_provider=provider,
        exclusive_processor=True,
        config=TraceConfig(
            hide_input_messages=True,
            hide_output_messages=True,
            hide_llm_invocation_parameters=True,
            hide_llm_tools=True,
        ),
    )
    return provider.get_tracer(__name__)


@contextmanager
def traced_run(tracer: Tracer, name: str, task: str) -> Generator[Span]:
    """One root span around a run, so the trace list shows the task."""
    attributes = {"openinference.span.kind": "AGENT", "input.value": task}
    with tracer.start_as_current_span(name, attributes=attributes) as span:
        yield span


def record_outcome(span: Span, answer: str, tags: Mapping[str, object]) -> None:
    """Put the answer on a run's root span, and ``tags`` on its trace, where MLflow filters."""
    span.set_attribute("output.value", answer)
    for key, value in tags.items():
        span.set_attribute(f"mlflow.traceTag.{key}", str(value))


def _post(line: str, server: str, experiment_id: str) -> None:
    request = urllib.request.Request(
        f"{server}/v1/traces",
        data=base64.b64decode(line.removeprefix(PREFIX).strip(), validate=True),
        headers={
            "Content-Type": "application/x-protobuf",
            "x-mlflow-experiment-id": experiment_id,
        },
    )
    with urllib.request.urlopen(request, timeout=5):
        pass


def upload(lines: Iterable[str], server: str, experiment_id: str) -> tuple[int, int]:
    """Post every span line to MLflow and return how many were sent and how many rejected.

    A box's output is untrusted and may be cut off mid-line, so a bad line is counted and
    skipped. An unreachable server is an error.
    """
    sent = rejected = 0
    for line in lines:
        if not line.startswith(PREFIX):
            continue
        try:
            _post(line, server, experiment_id)
            sent += 1
        except (ValueError, urllib.error.HTTPError):
            rejected += 1
    return sent, rejected


def follow(
    lines: Iterable[str], server: str, experiment_id: str, out: TextIO
) -> tuple[int, Path | None]:
    """Load span lines as they arrive and write every other line to ``out``.

    Tracing never fails a run: a line that cannot be loaded is appended to a file. Returns how
    many were sent and that file, if there is one.
    """
    # Spans are posted one at a time, which delays the box's output by one request each.
    # Queue them if that delay becomes measurable.
    sent, kept, reachable = 0, None, True
    for line in lines:
        if not line.startswith(PREFIX):
            out.write(line)
            out.flush()
            continue
        if reachable:
            try:
                _post(line, server, experiment_id)
                sent += 1
                continue
            except (ValueError, urllib.error.HTTPError):
                pass
            except OSError:
                reachable = False  # do not wait on a dead server for every span
        if kept is None:
            descriptor, name = tempfile.mkstemp(prefix="damascus-spans-", suffix=".log")
            os.close(descriptor)
            kept = Path(name)
        with kept.open("a") as file:
            file.write(line)
    return sent, kept


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load a box's spans into MLflow.")
    parser.add_argument(
        "--server", default=os.environ.get("DAMASCUS_MLFLOW", "http://127.0.0.1:5001")
    )
    parser.add_argument("--experiment-id", default="0")
    parser.add_argument("command", nargs="*", help="run this and load its spans; else read stdin")
    args = parser.parse_args(argv)
    if not args.command:
        sent, rejected = upload(sys.stdin, args.server, args.experiment_id)
        print(f"sent {sent} spans, rejected {rejected}")
        return 1 if rejected else 0  # so a caller keeps the log, which may be the only copy
    with subprocess.Popen(
        args.command, stdout=subprocess.PIPE, text=True, errors="replace"
    ) as run:
        assert run.stdout is not None
        sent, kept = follow(run.stdout, args.server, args.experiment_id, sys.stdout)
    if sent:
        print(f"traces: sent {sent} spans to {args.server}", file=sys.stderr)
    if kept:
        print(
            f"traces: some spans were not loaded (is `just mlflow` running?); load them with\n"
            f"  PYTHONPATH=src uv run python -m damascus.tracing < {kept}",
            file=sys.stderr,
        )
    return run.returncode


if __name__ == "__main__":
    sys.exit(main())
