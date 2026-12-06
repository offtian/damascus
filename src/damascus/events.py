"""The event log: what a session did, in order, with secrets redacted before it is stored.

A box can reach only the relay, so its spans arrive as the lines `damascus.tracing` makes it
print, and this module runs on the orchestrator's side of that. `events_from_line` turns a line
into events; `EventWriter` stores them in `session_events`. `emit` only queues an event. A thread
numbers the queued events per session, runs every string in them through `scan`, and writes
whatever has queued up as one transaction, so a write is all or nothing and an event the writer
reported committed survives a crash of the process. Events still in the queue do not.

MLflow gets the same spans unscanned, as a debugging view. Nothing in memory reads from it.
"""

import asyncio
import base64
import math
import queue
import threading
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, JsonValue

from damascus import db
from damascus.scan import scan
from damascus.tracing import PREFIX


class HarnessEvent(BaseModel):
    """One thing a session did. The writer numbers `seq` when it stores the event."""

    model_config = ConfigDict(frozen=True)

    session_id: UUID
    event_type: str  # the span kind in lower case: "llm", "tool", "agent", "chain"
    occurred_at: datetime
    seq: int = 0
    agent_id: str | None = None
    tool_name: str | None = None
    payload: dict[str, JsonValue]


class EventSink(Protocol):
    async def emit(self, event: HarnessEvent) -> None: ...


def _value(value: AnyValue) -> JsonValue:
    match value.WhichOneof("value"):
        case "string_value":
            return value.string_value
        case "int_value":
            return value.int_value
        case "double_value":
            return value.double_value if math.isfinite(value.double_value) else None
        case "bool_value":
            return value.bool_value
        case _:
            return None


def events_from_line(session_id: UUID, line: str) -> list[HarnessEvent]:
    """The events in one span line of a box's output; ValueError if the line is not one.

    A box's output is untrusted and may be cut off mid-line, so the caller decides what to do
    with a line that is not valid.
    """
    request = ExportTraceServiceRequest()
    try:
        request.ParseFromString(base64.b64decode(line.removeprefix(PREFIX).strip(), validate=True))
    except DecodeError as error:
        raise ValueError("not a span") from error
    events: list[HarnessEvent] = []
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            for span in scope.spans:
                attributes = {a.key: _value(a.value) for a in span.attributes}
                kind = attributes.pop("openinference.span.kind", None)
                tool = attributes.pop("tool.name", None)
                agent = attributes.get("agent.name")
                ended = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
                    microseconds=span.end_time_unix_nano // 1000
                )
                events.append(
                    HarnessEvent(
                        session_id=session_id,
                        event_type=str(kind or "span").lower(),
                        occurred_at=ended,
                        agent_id=str(agent) if agent is not None else None,
                        tool_name=str(tool) if tool is not None else None,
                        payload={"name": span.name, **attributes},
                    )
                )
    return events


def _clean(value: JsonValue) -> JsonValue:
    """`value` with its strings scanned. A NUL is dropped first: Postgres refuses it in text."""
    if isinstance(value, str):
        return scan(value.replace("\x00", ""))
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {scan(key.replace("\x00", "")): _clean(item) for key, item in value.items()}
    return value


def _text(value: str | None) -> str | None:
    return None if value is None else scan(value.replace("\x00", ""))


class EventWriter:
    """Stores events from a background thread, on its own connection to the database."""

    def __init__(self) -> None:
        self._conn = db.connect()
        self._queue: queue.Queue[HarnessEvent | None] = queue.Queue()
        self._error: Exception | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    async def emit(self, event: HarnessEvent) -> None:
        """Queue an event. Raises the error that stopped the writer, if one did."""
        if self._error:
            raise self._error
        self._queue.put_nowait(event)

    async def flush(self) -> None:
        """Wait until everything emitted so far is committed."""
        await asyncio.to_thread(self._queue.join)
        if self._error:
            raise self._error

    async def close(self) -> None:
        await self.flush()
        self._queue.put_nowait(None)
        await asyncio.to_thread(self._thread.join)
        self._conn.close()

    def _run(self) -> None:
        next_seq: dict[UUID, int] = {}
        batch: list[HarnessEvent | None] = []
        try:
            while True:
                batch = [self._queue.get()]
                while not self._queue.empty():
                    batch.append(self._queue.get_nowait())
                self._write([event for event in batch if event], next_seq)
                for _ in batch:
                    self._queue.task_done()
                if None in batch:
                    return
                batch = []
        except Exception as error:
            self._error = error
            for _ in batch:
                self._queue.task_done()
            self._queue.shutdown(immediate=True)  # releases whoever waits in `flush`

    def _write(self, events: list[HarnessEvent], next_seq: dict[UUID, int]) -> None:
        rows: list[tuple[object, ...]] = []
        for event in events:
            if event.session_id not in next_seq:
                row = self._conn.execute(
                    "select coalesce(max(seq) + 1, 0) from session_events where session_id = %s",
                    (event.session_id,),
                ).fetchone()
                assert row
                next_seq[event.session_id] = int(str(row[0]))
            seq = next_seq[event.session_id]
            next_seq[event.session_id] = seq + 1
            payload = _clean(event.payload)
            rows.append(
                (
                    event.session_id,
                    seq,
                    _text(event.agent_id),
                    _text(event.event_type),
                    _text(event.tool_name),
                    Jsonb(payload),
                    event.occurred_at,
                )
            )
        with self._conn.cursor() as cursor:
            cursor.executemany(
                "insert into session_events"
                " (session_id, seq, agent_id, event_type, tool_name, payload, occurred_at)"
                " values (%s, %s, %s, %s, %s, %s, %s)",
                rows,
            )
        self._conn.commit()  # the batch, all at once
