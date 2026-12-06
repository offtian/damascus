"""The long-running orchestrator process: `python -m damascus.service`.

One process runs the Temporal worker for the ticket workflows, and beside it the jobs that need a
clock or a socket: a poll of GitHub for outcomes (`github_events.reconcile`), a send of the queued
thread posts (`progress.flush`) and, if the settings turn it on, the webhook server. Each job runs
on its own interval; a tick that fails is logged and the job tries again at the next one, so one
bad tick never ends the service. SIGINT and SIGTERM stop the jobs, the server and the worker in
that order, after the running tick finishes.

The Slack side is not imported here. `main` takes the sender of thread posts (`post`), more
periodic jobs (`jobs`) and long-running listeners (`listeners`, each given the ticket starter and
the stop event), so a Slack app is wired in by passing them. Without a sender the queued posts
stay queued.

GitHub is polled with a read-only installation token, minted for each run. Without the App's id
and key (`DAMASCUS_APP_ID`, `DAMASCUS_APP_KEY`), reconcile is off and the log says which is
missing. The service is not tied to a repository: reconcile polls each repository that a ticket
here (`thread_drafts.repo`) was made for and that has an unfinished ticket, and a webhook for any
other repository is ignored. The webhook secret is read from `DAMASCUS_WEBHOOK_SECRET`. None of
these is a setting, since settings are handed to every box, and none is logged.
"""

import asyncio
import contextlib
import logging
import os
import re
import signal
import threading
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from temporalio.worker import Worker

from damascus import chat, db, orchestrator, pr, progress, settings, tickets, webhook
from damascus.contracts import REPO_PATTERN, WorkPackage
from damascus.github_events import GitHubEvents
from damascus.tickets import Builds, TemporalBuilds

log = logging.getLogger(__name__)

READ_ONLY = {"pull_requests": "read"}  # all a poll needs from the installation token
SHUTDOWN_GRACE = timedelta(seconds=30)  # running box activities may finish their cleanup

# Every activity the ticket workflow calls; a test checks none of the module's is missing.
ACTIVITIES = (
    orchestrator.check_protected_paths,
    orchestrator.build_image,
    orchestrator.run_dev_box,
    orchestrator.run_review_box,
    orchestrator.run_gate_tests,
    orchestrator.open_pr,
    orchestrator.post_progress,
)


@dataclass(frozen=True)
class Job:
    name: str
    seconds: float  # waited after each tick before the next one
    run: Callable[[], Awaitable[object]]


type Listener = Callable[[Builds, asyncio.Event], Coroutine[Any, Any, None]]
type Wait = Callable[[asyncio.Event, float], Awaitable[None]]


async def wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    """Sleep for `seconds`, or return at once when `stop` is set."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def run_job(job: Job, stop: asyncio.Event, wait: Wait = wait_or_stop) -> None:
    """Tick now, then after each wait, until `stop` is set. A failing tick is logged, not raised;
    only cancellation ends the job early."""
    while not stop.is_set():
        try:
            await job.run()
        except Exception:
            log.exception("%s failed; trying again in %s seconds", job.name, job.seconds)
        await wait(stop, job.seconds)


async def run_jobs(jobs: Sequence[Job], stop: asyncio.Event, wait: Wait = wait_or_stop) -> None:
    await asyncio.gather(*(run_job(job, stop, wait) for job in jobs))


class OnLoop:
    """`Builds` for code on another thread: each call runs on the loop that owns the Temporal
    client, which cannot be used from a second loop."""

    def __init__(self, builds: Builds, loop: asyncio.AbstractEventLoop) -> None:
        self._builds, self._loop = builds, loop

    async def _run(self, call: Coroutine[Any, Any, None]) -> None:
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(call, self._loop))

    async def start(self, package: WorkPackage) -> None:
        await self._run(self._builds.start(package))

    async def cancel(self, ticket_id: UUID, spec_revision: int) -> None:
        await self._run(self._builds.cancel(ticket_id, spec_revision))

    async def merged(self, ticket_id: UUID, spec_revision: int, pr_url: str) -> None:
        await self._run(self._builds.merged(ticket_id, spec_revision, pr_url))


def reconcile_here(
    app_id: str,
    key: Path,
    builds: Builds,
    token_for: Callable[..., str] = pr.installation_token,
    api: pr.Api = pr.api,
) -> int:
    """One poll of every repository with a ticket still open, on the calling thread: for each, a
    fresh read-only token and a connection of its own; the outcomes that were missing. One
    repository failing is logged and the rest are still polled. It blocks, so the service runs
    it off the worker's loop."""
    with db.connect() as conn:
        repos = chat.ticket_repos(conn)
    added = 0
    for repo in repos:
        try:
            token = token_for(repo, app_id, key, permissions=READ_ONLY)
            with db.connect() as conn:
                added += asyncio.run(GitHubEvents(conn, builds, repo=repo).reconcile(api, token))
        except Exception:
            log.exception("reconcile of %s failed", repo)
    return added


def flush_here(post: progress.Post) -> int:
    with db.connect() as conn:
        return progress.flush(conn, post)


def build_jobs(
    env: Mapping[str, str],
    builds: Builds,
    loop: asyncio.AbstractEventLoop,
    post: progress.Post | None,
    extra: Sequence[Job] = (),
) -> list[Job]:
    """The periodic jobs this process can run with what it was given."""
    values = settings.get()
    jobs: list[Job] = []
    missing = [
        name
        for name, absent in (
            ("DAMASCUS_APP_ID", not env.get("DAMASCUS_APP_ID")),
            ("DAMASCUS_APP_KEY", not Path(env.get("DAMASCUS_APP_KEY", "")).is_file()),
        )
        if absent
    ]
    if missing:
        log.warning("reconcile is off; missing or unusable: %s", ", ".join(missing))
    else:
        app_id, key = env["DAMASCUS_APP_ID"], Path(env["DAMASCUS_APP_KEY"])
        on_loop = OnLoop(builds, loop)

        async def reconcile() -> None:
            added = await asyncio.to_thread(reconcile_here, app_id, key, on_loop)
            if added:
                log.info("reconcile stored %d outcomes that no delivery brought", added)

        jobs.append(Job("reconcile", values.reconcile_seconds, reconcile))
    if post is None:
        log.warning("no sender for thread posts; queued posts stay queued")
    else:
        sender = post

        async def flush() -> None:
            sent = await asyncio.to_thread(flush_here, sender)
            if sent:
                log.info("sent %d thread posts", sent)

        jobs.append(Job("flush", values.flush_seconds, flush))
    return [*jobs, *extra]


def build_webhook(
    env: Mapping[str, str], builds: Builds, loop: asyncio.AbstractEventLoop
) -> ThreadingHTTPServer | None:
    """The webhook server if the settings turn it on and it can verify what it receives."""
    values = settings.get()
    if not values.webhook_enabled:
        return None
    secret = env.get("DAMASCUS_WEBHOOK_SECRET", "")
    if not secret:
        log.warning("the webhook server is off: it needs DAMASCUS_WEBHOOK_SECRET")
        return None
    events = OnLoop(builds, loop)

    def deliver(event: str, payload: dict[str, Any]) -> int:
        """Hand a verified delivery to the handlers if it is for a repository we built in."""
        repository: Any = payload.get("repository")
        name: Any = (
            cast(dict[str, Any], repository).get("full_name")
            if isinstance(repository, dict)
            else None
        )
        if not isinstance(name, str) or not re.fullmatch(REPO_PATTERN, name):
            log.warning("webhook: a %s delivery named no valid repository", event)
            return 0
        with db.connect() as conn:
            if not chat.has_ticket_in(conn, name):
                log.info(
                    "webhook: ignoring a %s delivery for %s, which has no ticket here", event, name
                )
                return 0
            return asyncio.run(GitHubEvents(conn, events, repo=name).handle(event, payload))

    return webhook.make_server(
        values.webhook_host,
        values.webhook_port,
        secret.encode(),
        values.webhook_max_bytes,
        deliver,
    )


async def serve(
    stop: asyncio.Event,
    *,
    post: progress.Post | None = None,
    jobs: Sequence[Job] = (),
    listeners: Sequence[Listener] = (),
    env: Mapping[str, str] = os.environ,
) -> None:
    """Run until `stop` is set, or until the worker dies, which is raised once the rest is
    stopped."""
    loop = asyncio.get_running_loop()
    client = await tickets.connect()
    builds = TemporalBuilds(client, orchestrator.TASK_QUEUE)
    worker = Worker(
        client,
        task_queue=orchestrator.TASK_QUEUE,
        workflows=[orchestrator.TicketWorkflow],
        activities=list(ACTIVITIES),
        graceful_shutdown_timeout=SHUTDOWN_GRACE,
    )
    server = build_webhook(env, builds, loop)
    if server is not None:
        threading.Thread(target=server.serve_forever, name="webhook", daemon=True).start()
        log.info("webhook server on %s:%d", *server.server_address[:2])
    worker_task = asyncio.create_task(worker.run())
    stopped = asyncio.create_task(stop.wait())
    background: list[asyncio.Task[None]] = [
        asyncio.create_task(run_jobs(build_jobs(env, builds, loop, post, jobs), stop)),
        *(asyncio.create_task(listen(builds, stop)) for listen in listeners),
    ]
    try:
        await asyncio.wait({worker_task, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop.set()
        stopped.cancel()
        if server is not None:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
        for outcome in await asyncio.gather(*background, return_exceptions=True):
            if isinstance(outcome, BaseException):
                log.error("a background task ended with %r", outcome)
        await worker.shutdown()
    worker_task.result()  # a worker that died is the service's failure


class Interrupts:
    """The first signal asks for a clean stop; a second ends the process at once, which a tick
    stuck in a blocking call would otherwise delay."""

    def __init__(self, stop: asyncio.Event, leave: Callable[[int], object] = os._exit) -> None:
        self._stop, self._leave, self._seen = stop, leave, 0

    def __call__(self) -> None:
        self._seen += 1
        if self._seen == 1:
            log.info("stopping")
            self._stop.set()
        else:
            self._leave(1)


async def run(
    post: progress.Post | None, jobs: Sequence[Job], listeners: Sequence[Listener]
) -> None:
    loop, stop = asyncio.get_running_loop(), asyncio.Event()

    on_signal = Interrupts(stop)
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, on_signal)
    await serve(stop, post=post, jobs=jobs, listeners=listeners)


def main(
    *,
    post: progress.Post | None = None,
    jobs: Sequence[Job] = (),
    listeners: Sequence[Listener] = (),
) -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    asyncio.run(run(post, jobs, listeners))


if __name__ == "__main__":
    main()
