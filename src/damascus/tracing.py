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
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

from openinference.instrumentation import TraceConfig
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Span, Tracer

PREFIX = "OTLP "


class _LineExporter(SpanExporter):
    def __init__(self, out: TextIO) -> None:
        self._out = out

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        payload = encode_spans(spans).SerializeToString()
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
    # ponytail: posts one span at a time while the box waits; queue them if that ever shows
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
    with subprocess.Popen(args.command, stdout=subprocess.PIPE, text=True, errors="replace") as run:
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
