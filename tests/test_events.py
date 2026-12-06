import asyncio
import base64
import json
import os
import signal
import statistics
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from pg_env import cluster
from pydantic import JsonValue

from damascus import db, settings, tracing
from damascus.events import EventWriter, HarnessEvent, events_from_line
from damascus.scan import scan

ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with cluster() as url:
        yield url


@pytest.fixture(scope="session")
def migrated_url(postgres_url: str) -> str:
    with psycopg.connect(postgres_url) as conn:
        db.migrate(conn)
    return postgres_url


@pytest.fixture
def url(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """An empty event log in the cluster, which `EventWriter` and `db.connect` find."""
    monkeypatch.setattr(settings, "get", lambda: settings.Settings(database_url=migrated_url))
    with psycopg.connect(migrated_url) as conn:
        conn.execute("truncate session_events")
    return migrated_url


def line(name: str, **attributes: str | int) -> str:
    """A span line as a box prints it."""
    request = ExportTraceServiceRequest()
    span = request.resource_spans.add().scope_spans.add().spans.add()
    span.name = name
    span.end_time_unix_nano = 1_796_585_207_198_820_096
    for key, value in attributes.items():
        any_value = (
            AnyValue(string_value=value) if isinstance(value, str) else AnyValue(int_value=value)
        )
        span.attributes.append(KeyValue(key=key.replace("__", "."), value=any_value))
    return tracing.PREFIX + base64.b64encode(request.SerializeToString()).decode()


def event(session: UUID, **payload: JsonValue) -> HarnessEvent:
    return HarnessEvent(
        session_id=session, event_type="tool", occurred_at=datetime.now(UTC), payload=payload
    )


def rows(url: str, session: UUID) -> list[tuple[int, dict[str, object]]]:
    with psycopg.connect(url) as conn:
        found = conn.execute(
            "select seq, payload from session_events where session_id = %s order by seq",
            (session,),
        ).fetchall()
    return [(seq, payload) for seq, payload in found]


def test_a_span_line_becomes_an_event() -> None:
    session = uuid4()
    [tool] = events_from_line(
        session,
        line(
            "run_tests",
            openinference__span__kind="TOOL",
            tool__name="run_tests",
            input__value='{"path": "tests"}',
            llm__token_count__total=5,
        ),
    )
    assert (tool.session_id, tool.event_type, tool.tool_name) == (session, "tool", "run_tests")
    assert tool.occurred_at == datetime(2026, 12, 6, 19, 26, 47, 198820, tzinfo=UTC)
    assert tool.payload == {
        "name": "run_tests",
        "input.value": '{"path": "tests"}',
        "llm.token_count.total": 5,
    }
    [agent] = events_from_line(
        session, line("dev", openinference__span__kind="AGENT", agent__name="dev")
    )
    assert (agent.event_type, agent.agent_id, agent.tool_name) == ("agent", "dev", None)


@pytest.mark.parametrize(
    "bad", ["OTLP not base64!", "OTLP " + base64.b64encode(b"\xff\xff").decode()]
)
def test_a_line_that_is_not_a_span_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match=r"base64|not a span|Incorrect"):
        events_from_line(uuid4(), bad)


def test_events_are_stored_in_order_and_numbered_per_session(url: str) -> None:
    first, second = uuid4(), uuid4()

    async def run() -> None:
        writer = EventWriter()
        for i in range(30):
            await writer.emit(event(first, i=str(i)))
            await writer.emit(event(second, i=str(i)))
        await writer.close()

    asyncio.run(run())
    for session in (first, second):
        stored = rows(url, session)
        assert [seq for seq, _ in stored] == list(range(30))
        assert [payload["i"] for _, payload in stored] == [str(i) for i in range(30)]


# Twenty secrets of different shapes, each in text of the kind it turns up in. They are made up.
# Two are joined from parts, as the scan tests build theirs, so that the file holds no complete
# token for a repository's secret scanner to report; the value the scan sees is the same.
PLANTED = [
    ("ghp_Zx81KqPd04LmNv7TyUe92AbCdEfGhIjKlMn", "here you go: {}"),
    ("github_pat_11ABCDEFG0aBcDeFgHiJk_LmNoPqRsTuVwXyZ0123456789aBcDeFgHiJkLmNo", "{}"),
    ("gho_16C7e42F292c6912E7710c838347Ae178B4a", "git clone https://x:{}@github.com/o/r"),
    ("xoxb-" + "263094782015-1493023548342-Hq7uRmZ2KpLw9XvTnSc4YdEa", "{}"),
    ("xapp-1-A02BCDEFGHI-1234567890123-0a1b2c3d4e5f60718293a4b5c6d7e8f9", "{}"),
    ("sk-ant-api03-Qm4Xk9Wz2VbNp7RtLc5YhDfGjA8sUe1oIi3KwZx6Cv-Pq0Mn_Ty", "key is {}"),
    ("sk-proj-Hk29Lm4Qw8Zx1Vn7Bt5Rc3Yd6Fg0Ja", "OPENAI_API_KEY={}"),
    ("sk-4fK9dQ2mXz7LcVb1NtYw8RpHj3AuEs6GiO5Tq0WyBn2CvZa", "{}"),
    ("AKIAJ5Q2W7E9R1T3Y6U8", "aws_access_key_id = {}"),
    ("wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "aws_secret_access_key = {}"),
    (
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj",
        "-----BEGIN PRIVATE KEY-----\n{}\n-----END PRIVATE KEY-----",
    ),
    ("abc123def456ghi789xyz", "Authorization: Bearer {}"),
    ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27", "{}"),
    ("S3cr3tPassw0rdForTheDb", "postgresql://admin:{}@db.internal:5432/app"),
    ("AIzaSyD4kLm9Qw2Xe7Vn1Bt5Rc3Yd6FgJaHs0Ui", "{}"),
    ("hf_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789", "{}"),
    ("npm_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789", "//registry.npmjs.org/:_authToken={}"),
    ("Zk3pQ9vXm2LrT7yWc5NbH8dFa1JgUe4oIsRn6KtYx0Vq", "the value is {}"),
    ("Vn8!qLz29xY pQ", 'config = {{"client_secret": "{}"}}'),
    ("glpat-" + "xY7aBcDeFgHiJkLmNoPq", "export GITLAB_TOKEN={}"),
]


def test_planted_secrets_never_reach_the_stored_rows(url: str) -> None:
    assert len({secret for secret, _ in PLANTED}) == 20
    session = uuid4()
    lines: list[str] = []
    for secret, context in PLANTED:
        text = context.format(secret)
        lines += [
            line(  # in a tool's arguments
                "bash",
                openinference__span__kind="TOOL",
                tool__name="bash",
                input__value=json.dumps({"command": f"echo ok; {text}"}),
            ),
            line(  # in its output
                "bash", openinference__span__kind="TOOL", tool__name="bash", output__value=text
            ),
            line(  # in a prompt
                "response",
                openinference__span__kind="LLM",
                input__value=json.dumps({"messages": [{"role": "user", "content": text}]}),
            ),
        ]

    async def run() -> None:
        writer = EventWriter()
        for each in lines:
            for planted in events_from_line(session, each):
                await writer.emit(planted)
        await writer.close()

    asyncio.run(run())
    with psycopg.connect(url) as conn:
        stored = conn.execute("select t::text from session_events t").fetchall()
    assert len(stored) == 60
    everything = "\n".join(row[0] for row in stored)
    assert "echo ok" in everything  # the rest of the text is kept
    for secret, _ in PLANTED:
        assert secret not in everything
        assert json.dumps(secret)[1:-1] not in everything  # nor as JSON escapes it


def test_a_nul_character_does_not_stop_the_writer(url: str) -> None:
    session = uuid4()

    async def run() -> None:
        writer = EventWriter()
        await writer.emit(event(session, note="a\x00b"))
        await writer.close()

    asyncio.run(run())
    assert rows(url, session) == [(0, {"note": "ab"})]


def test_a_failed_write_is_raised_to_whoever_waits(url: str) -> None:
    async def run() -> None:
        writer = EventWriter()
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("alter table session_events rename to elsewhere")
            try:
                await writer.emit(event(uuid4(), note="lost"))
                with pytest.raises(psycopg.errors.UndefinedTable):
                    await writer.flush()
                with pytest.raises(psycopg.errors.UndefinedTable):
                    await writer.emit(event(uuid4(), note="refused"))
            finally:
                conn.execute("alter table elsewhere rename to session_events")

    asyncio.run(run())


CRASH_WRITER = """
import asyncio, sys
from datetime import UTC, datetime
from uuid import UUID
from damascus.events import EventWriter, HarnessEvent

def make(session, i):
    return HarnessEvent(session_id=session, event_type="tool", occurred_at=datetime.now(UTC),
                        payload={"i": i})

async def main():
    session, committed = UUID(sys.argv[1]), int(sys.argv[2])
    writer = EventWriter()
    for i in range(committed):
        await writer.emit(make(session, i))
    await writer.flush()
    print("committed", committed, flush=True)
    i = committed
    while True:  # keeps writing until it is killed
        await writer.emit(make(session, i))
        i += 1
        await asyncio.sleep(0.001)

asyncio.run(main())
"""


def test_events_reported_committed_survive_a_killed_writer(url: str) -> None:
    session, committed = uuid4(), 200
    env = {**os.environ, "DAMASCUS_DATABASE_URL": url, "PYTHONPATH": str(ROOT / "src")}
    with subprocess.Popen(
        [sys.executable, "-c", CRASH_WRITER, str(session), str(committed)],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    ) as child:
        assert child.stdout
        assert child.stdout.readline() == f"committed {committed}\n"
        time.sleep(0.05)  # let it write more, so the kill lands between batches or inside one
        child.send_signal(signal.SIGKILL)
        child.wait()
    survivors = rows(url, session)
    assert len(survivors) >= committed
    # No gap and no repeat: what is there is a prefix of what was emitted, in order.
    assert [seq for seq, _ in survivors] == list(range(len(survivors)))
    assert [payload["i"] for _, payload in survivors] == list(range(len(survivors)))

    async def resume() -> None:
        writer = EventWriter()
        await writer.emit(event(session, after="restart"))
        await writer.close()

    asyncio.run(resume())
    resumed = rows(url, session)
    assert [seq for seq, _ in resumed] == list(range(len(survivors) + 1))
    assert resumed[-1][1] == {"after": "restart"}


def test_emit_adds_under_5_ms_at_p95_and_scanning_is_measured_apart(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    session = uuid4()
    body = json.dumps({"messages": [{"role": "user", "content": "lorem ipsum dolor " * 120}]})
    spans = [event(session, **{"input.value": body, "i": str(i)}) for i in range(3000)]
    seconds: list[float] = []

    async def run() -> None:
        writer = EventWriter()
        for span in spans:
            start = time.perf_counter()
            await writer.emit(span)
            seconds.append(time.perf_counter() - start)
            await asyncio.sleep(0)  # the writer thread runs while spans keep coming
        await writer.close()

    asyncio.run(run())
    assert len(rows(url, session)) == 3000
    p95 = statistics.quantiles(seconds, n=100)[94] * 1000
    with capsys.disabled():
        print(f"\nemit p95 {p95:.3f} ms over {len(spans)} spans of {len(body)} bytes")
    assert p95 < 5

    started = time.perf_counter()
    for _ in range(300):
        scan(body)
    per_span = (time.perf_counter() - started) / 300 * 1000
    with capsys.disabled():
        print(f"scan {per_span:.3f} ms per span of {len(body)} bytes")
