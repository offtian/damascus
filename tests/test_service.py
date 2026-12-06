"""The service: its scheduler, its jobs, the reconcile poll and a run on a Temporal server."""

import asyncio
import hashlib
import hmac
import json
import logging
import threading
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from pg_env import cluster
from test_orchestrator import dev_server
from test_slack_surface import REPO, FakeBuilds, number, pull, run, stamp, ticket_of

from damascus import db, orchestrator, progress, service, settings
from damascus.settings import Settings

NEVER = 10**9


class Clock:
    """Stands in for waiting: records each wait and stops the loop after `ticks` of them."""

    def __init__(self, stop: asyncio.Event, ticks: int) -> None:
        self.stop, self.ticks, self.waits = stop, ticks, list[float]()

    async def __call__(self, stop: asyncio.Event, seconds: float) -> None:
        self.waits.append(seconds)
        if len(self.waits) >= self.ticks:
            self.stop.set()
        await asyncio.sleep(0)


def use(monkeypatch: pytest.MonkeyPatch, **values: Any) -> Settings:
    current = Settings(**values)
    monkeypatch.setattr(settings, "get", lambda: current)
    return current


# The scheduler


def test_a_job_runs_on_each_interval_until_stopped() -> None:
    async def scenario() -> tuple[int, list[float]]:
        stop, ticks = asyncio.Event(), list[int]()

        async def tick() -> None:
            ticks.append(1)

        clock = Clock(stop, 3)
        await service.run_job(service.Job("count", 7, tick), stop, clock)
        return len(ticks), clock.waits

    assert asyncio.run(scenario()) == (3, [7, 7, 7])


def test_a_failing_tick_is_logged_and_the_next_one_runs(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> int:
        stop, ticks = asyncio.Event(), list[int]()

        async def tick() -> None:
            ticks.append(1)
            if len(ticks) == 1:
                raise RuntimeError("GitHub is down")

        await service.run_job(service.Job("poll", 1, tick), stop, Clock(stop, 2))
        return len(ticks)

    with caplog.at_level(logging.ERROR):
        assert asyncio.run(scenario()) == 2
    assert "poll failed" in caplog.text
    assert "GitHub is down" in caplog.text


def test_a_job_that_always_fails_never_ends_the_others() -> None:
    async def scenario() -> int:
        stop, good = asyncio.Event(), list[int]()

        async def bad() -> None:
            raise RuntimeError

        async def fine() -> None:
            good.append(1)

        jobs = [service.Job("bad", 1, bad), service.Job("fine", 1, fine)]
        await service.run_jobs(jobs, stop, Clock(stop, 6))
        return len(good)

    assert asyncio.run(scenario()) >= 2


def test_stopping_interrupts_a_wait_and_runs_no_more_ticks() -> None:
    async def scenario() -> int:
        stop, ticks = asyncio.Event(), list[int]()

        async def tick() -> None:
            ticks.append(1)

        task = asyncio.create_task(service.run_jobs([service.Job("slow", NEVER, tick)], stop))
        while not ticks:
            await asyncio.sleep(0)
        stop.set()
        await asyncio.wait_for(task, timeout=5)  # returns long before the interval is over
        return len(ticks)

    assert asyncio.run(scenario()) == 1


def test_a_job_already_stopped_does_not_tick() -> None:
    async def scenario() -> int:
        stop, ticks = asyncio.Event(), list[int]()
        stop.set()

        async def tick() -> None:
            ticks.append(1)

        await service.run_job(service.Job("late", 1, tick), stop)
        return len(ticks)

    assert asyncio.run(scenario()) == 0


# Which jobs a process can run


def names(jobs: list[service.Job]) -> list[str]:
    return [job.name for job in jobs]


def build(env: dict[str, str], post: progress.Post | None = None) -> list[service.Job]:
    async def make() -> list[service.Job]:
        return service.build_jobs(env, FakeBuilds(), asyncio.get_running_loop(), post)

    return asyncio.run(make())


def test_without_app_credentials_only_reconcile_is_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    use(monkeypatch, github_repo=REPO)
    with caplog.at_level(logging.WARNING):
        jobs = build({}, lambda channel, ts, text: None)
    assert names(jobs) == ["flush"]
    assert "reconcile is off" in caplog.text
    assert "DAMASCUS_APP_ID" in caplog.text
    assert "DAMASCUS_APP_KEY" in caplog.text


def test_a_key_path_that_is_not_a_file_disables_reconcile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use(monkeypatch, github_repo=REPO)
    assert (
        names(build({"DAMASCUS_APP_ID": "1", "DAMASCUS_APP_KEY": str(tmp_path / "x.pem")})) == []
    )


def test_credentials_without_a_repository_disable_reconcile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use(monkeypatch)
    key = tmp_path / "key.pem"
    key.write_text("not a real key")
    with caplog.at_level(logging.WARNING):
        jobs = build({"DAMASCUS_APP_ID": "1", "DAMASCUS_APP_KEY": str(key)})
    assert names(jobs) == []
    assert "DAMASCUS_GITHUB_REPO" in caplog.text
    assert "not a real key" not in caplog.text


def test_everything_given_means_both_jobs_on_the_settings_intervals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use(monkeypatch, github_repo=REPO, reconcile_seconds=111, flush_seconds=22)
    key = tmp_path / "key.pem"
    key.write_text("pem")
    env = {"DAMASCUS_APP_ID": "1", "DAMASCUS_APP_KEY": str(key)}
    jobs = build(env, lambda channel, ts, text: None)
    assert [(job.name, job.seconds) for job in jobs] == [("reconcile", 111), ("flush", 22)]


def test_the_webhook_needs_the_setting_and_a_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def make(env: dict[str, str]) -> object:
        return service.build_webhook(env, FakeBuilds(), asyncio.get_running_loop())

    use(monkeypatch, github_repo=REPO)
    assert asyncio.run(make({"DAMASCUS_WEBHOOK_SECRET": "s"})) is None  # off by default
    use(monkeypatch, github_repo=REPO, webhook_enabled=True)
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(make({"DAMASCUS_WEBHOOK_SECRET": ""})) is None
    assert "DAMASCUS_WEBHOOK_SECRET" in caplog.text


def test_the_worker_runs_every_activity_the_orchestrator_defines() -> None:
    defined = {
        value
        for value in vars(orchestrator).values()
        if callable(value) and hasattr(value, "__temporal_activity_definition")
    }
    assert defined == set(service.ACTIVITIES)


# The poll, against a real Postgres


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    with cluster() as url:
        with psycopg.connect(url) as conn:
            db.migrate(conn)
        yield url


def test_a_poll_stores_what_the_api_says_and_asks_for_a_read_only_token(
    monkeypatch: pytest.MonkeyPatch, postgres_url: str
) -> None:
    use(monkeypatch, database_url=postgres_url)
    builds = FakeBuilds()
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _, _, ticket = ticket_of(conn, builds)
    n = number()
    merged = pull(ticket, n, state="closed", merged_at=stamp(), closed_at=stamp())
    asked: list[dict[str, str]] = []

    def token_for(repo: str, app_id: str, key: Path, permissions: dict[str, str]) -> str:
        asked.append(permissions)
        return "token"

    def api(method: str, path: str, token: str, body: dict[str, Any] | None) -> Any:
        assert (method, token, body) == ("GET", "token", None)
        return [merged] if path.startswith(f"/repos/{REPO}/pulls?") else []

    poll: Callable[[], int] = lambda: service.reconcile_here(  # noqa: E731
        REPO, "1", Path("k"), builds, token_for, api
    )
    assert poll() == 2  # opened and merged
    assert poll() == 0  # nothing new the second time
    assert asked == [{"pull_requests": "read"}] * 2
    assert next(call[:2] for call in builds.merged_calls) == (ticket, 1)


def test_a_signed_delivery_reaches_the_handlers_and_is_stored_once(
    monkeypatch: pytest.MonkeyPatch, postgres_url: str
) -> None:
    use(
        monkeypatch,
        database_url=postgres_url,
        github_repo=REPO,
        webhook_enabled=True,
        webhook_port=0,
    )
    builds = FakeBuilds()
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _, _, ticket = ticket_of(conn, builds)
    n = number()
    body = json.dumps(
        {
            "action": "closed",
            "repository": {"full_name": REPO},
            "pull_request": pull(ticket, n, state="closed", merged_at=stamp(), closed_at=stamp()),
        }
    ).encode()
    signature = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()

    async def scenario() -> list[int]:
        env = {"DAMASCUS_WEBHOOK_SECRET": "s3cret"}
        server = service.build_webhook(env, builds, asyncio.get_running_loop())
        assert server is not None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address[:2]
        request = urllib.request.Request(
            f"http://{host}:{port}/github",
            data=body,
            headers={"X-Hub-Signature-256": signature, "X-GitHub-Event": "pull_request"},
        )
        try:
            return [
                (await asyncio.to_thread(urllib.request.urlopen, request, None, 10)).status
                for _ in range(2)
            ]
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()

    assert asyncio.run(scenario()) == [204, 204]
    with psycopg.connect(postgres_url) as conn:
        found = conn.execute(
            "select kind from github_outcomes where repo = %s and pr_number = %s order by seq",
            (REPO, n),
        ).fetchall()
    assert [row[0] for row in found] == ["OPENED", "MERGED"]  # the repeat added nothing
    assert len(builds.merged_calls) == 2  # the workflow is told again, which is harmless


def test_calls_from_another_thread_run_on_the_loop_that_owns_the_client() -> None:
    async def scenario() -> bool:
        seen: list[asyncio.AbstractEventLoop] = []

        class Builds(FakeBuilds):
            async def merged(self, ticket_id: UUID, spec_revision: int, pr_url: str) -> None:
                seen.append(asyncio.get_running_loop())

        loop = asyncio.get_running_loop()
        on_loop = service.OnLoop(Builds(), loop)
        await asyncio.to_thread(asyncio.run, on_loop.merged(uuid4(), 1, "u"))
        return seen == [loop]

    assert asyncio.run(scenario())


# The whole process against a Temporal server


def test_the_service_runs_its_jobs_and_stops_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> list[str]:
        ticked: list[str] = []
        async with await dev_server() as env:
            use(
                monkeypatch,
                temporal_address=env.client.service_client.config.target_host,
                flush_seconds=1,
            )
            stop = asyncio.Event()

            async def tick() -> None:
                ticked.append("extra")
                stop.set()

            listening = asyncio.Event()

            async def listen(builds: object, stop: asyncio.Event) -> None:
                listening.set()
                await stop.wait()

            await asyncio.wait_for(
                service.serve(
                    stop, jobs=[service.Job("extra", NEVER, tick)], listeners=[listen], env={}
                ),
                timeout=60,
            )
            assert listening.is_set()
        return ticked

    assert run(scenario()) == ["extra"]
