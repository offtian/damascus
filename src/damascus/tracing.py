"""Trace agent runs with OpenInference and load them into a local MLflow server.

A box can reach only the model relay, so its spans leave as one line of text on stdout. On the
Mac, ``python -m damascus.tracing < box.log`` posts those lines to MLflow's OTLP endpoint.

MLflow is a debugging view. It holds prompts and tool output as they were, unscanned, and
nothing reads decisions from it.
"""

import argparse
import base64
import sys
import urllib.request
from collections.abc import Iterable

from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

PREFIX = "OTLP "


def start_tracing() -> InMemorySpanExporter:
    """Collect every Agents SDK span in memory. Call once, before the first run."""
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    # Exclusive: replaces the SDK's own processor, so nothing is sent to OpenAI.
    OpenAIAgentsInstrumentor().instrument(tracer_provider=provider, exclusive_processor=True)
    return spans


def dump(spans: InMemorySpanExporter) -> str:
    """The collected spans as one line, then forget them."""
    payload = encode_spans(spans.get_finished_spans()).SerializeToString()
    spans.clear()
    return PREFIX + base64.b64encode(payload).decode()


def upload(lines: Iterable[str], server: str, experiment_id: str) -> int:
    """Post every span line to MLflow and return how many were sent."""
    sent = 0
    for line in lines:
        if not line.startswith(PREFIX):
            continue
        request = urllib.request.Request(
            f"{server}/v1/traces",
            data=base64.b64decode(line.removeprefix(PREFIX), validate=False),
            headers={
                "Content-Type": "application/x-protobuf",
                "x-mlflow-experiment-id": experiment_id,
            },
        )
        with urllib.request.urlopen(request, timeout=30):
            sent += 1
    return sent


def main() -> None:
    parser = argparse.ArgumentParser(description="Load a box log's spans into MLflow.")
    parser.add_argument("--server", default="http://127.0.0.1:5001")
    parser.add_argument("--experiment-id", default="0")
    args = parser.parse_args()
    print(f"sent {upload(sys.stdin, args.server, args.experiment_id)} span batches")


if __name__ == "__main__":
    main()
