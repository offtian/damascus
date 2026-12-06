"""The Slack handlers, the progress posts and the GitHub outcomes, against a real Postgres."""

import asyncio
import hashlib
import hmac
import logging
import uuid
from collections.abc import Coroutine, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from pg_env import cluster

from damascus import db, outcomes, progress
from damascus.agents.spec import SpecDraft
from damascus.chat import Button, Chat, Reply, ticket_id_for
from damascus.contracts import Budget, WorkPackage
from damascus.gate import TestOutcome, Verdict
from damascus.github_events import GitHubEvents, verify_signature
from damascus.threads import ThreadEvent, ThreadState, ThreadStore

USER, STRANGER = "U-owner", "U-stranger"
REPO = "offtian/damascus"
BASE = "a" * 40
HEAD = "b" * 40
HUMAN_HEAD = "c" * 40
DRAFT = SpecDraft(
    spec="add a thing",
    acceptance_tests=("tests/test_thing.py::test_thing",),
    file_scope=("src/**",),
)


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with cluster() as url:
        with psycopg.connect(url) as conn:
            db.migrate(conn)
        yield url


@pytest.fixture
def conn(postgres_url: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(postgres_url, autocommit=True) as connection:
        yield connection


class FakeBuilds:
    """Records what the handlers ask for, in order, and stands in for running workflows."""

    def __init__(self) -> None:
        self.log: list[tuple[str, int]] = []
        self.packages: list[WorkPackage] = []
        self.merged_calls: list[tuple[UUID, int, str]] = []

    async def start(self, package: WorkPackage) -> None:
        self.log.append(("start", package.ticket.spec_revision))
        self.packages.append(package)

    async def cancel(self, ticket_id: UUID, spec_revision: int) -> None:
        self.log.append(("cancel", spec_revision))

    async def merged(self, ticket_id: UUID, spec_revision: int, pr_url: str) -> None:
        self.merged_calls.append((ticket_id, spec_revision, pr_url))


def chat(conn: psycopg.Connection[tuple[object, ...]], builds: FakeBuilds) -> Chat:
    return Chat(
        conn,
        builds,
        allowed=frozenset({USER}),
        repo=REPO,
        budget=Budget(max_turns=10, max_tokens=1000, max_minutes=60),
    )


def eid() -> str:
    return uuid.uuid4().hex


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def drafted(c: Chat, channel: str, ts: str, *, base: str = BASE) -> int:
    """Open a thread if it is new, and store a draft for it; the draft's revision."""
    await c.on_message(USER, channel, ts, eid())
    return await c.on_draft(channel, ts, eid(), DRAFT, base)


def thread() -> tuple[str, str]:
    return "C1", uuid.uuid4().hex


# Who is heard


def test_a_stranger_is_ignored_and_logged(
    conn: psycopg.Connection[tuple[object, ...]], caplog: pytest.LogCaptureFixture
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    with caplog.at_level(logging.WARNING):
        assert run(c.on_message(STRANGER, channel, ts, eid())) is Reply.IGNORED
    assert STRANGER in caplog.text
    assert ThreadStore(conn).state(channel, ts) is None


def test_a_stranger_cannot_press_approve(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    revision = run(drafted(c, channel, ts))
    reply = run(c.on_button(STRANGER, channel, ts, eid(), Button.APPROVE, revision))
    assert reply is Reply.IGNORED
    assert builds.log == []
    assert ThreadStore(conn).state(channel, ts) is ThreadState.AWAITING_APPROVAL


# The approval makes the ticket


def test_approve_starts_one_ticket_from_the_draft(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    revision = run(drafted(c, channel, ts))
    press = eid()
    assert run(c.on_button(USER, channel, ts, press, Button.APPROVE, revision)) is (
        Reply.BUILD_STARTED
    )
    # Slack delivers the press again after a crash: the same ticket is asked for, not a new one.
    run(c.on_button(USER, channel, ts, press, Button.APPROVE, revision))
    ticket = builds.packages[0].ticket
    assert {p.ticket.ticket_id for p in builds.packages} == {ticket_id_for(channel, ts, 1)}
    assert (ticket.spec, ticket.repo, ticket.base_commit, ticket.spec_revision) == (
        "add a thing",
        REPO,
        BASE,
        1,
    )
    assert ticket.acceptance_tests == DRAFT.acceptance_tests
    assert ThreadStore(conn).state(channel, ts) is ThreadState.BUILDING


def test_a_button_on_an_older_draft_does_nothing(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    first = run(drafted(c, channel, ts))
    run(c.on_button(USER, channel, ts, eid(), Button.REVISE, first))
    second = run(c.on_draft(channel, ts, eid(), DRAFT, BASE))
    assert (first, second) == (1, 2)
    assert run(c.on_button(USER, channel, ts, eid(), Button.APPROVE, first)) is Reply.STALE
    assert builds.log == []


def test_a_draft_is_refused_unless_the_thread_is_drafting(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    run(drafted(c, channel, ts))
    with pytest.raises(ValueError):
        run(c.on_draft(channel, ts, eid(), DRAFT, BASE))


# A message while a ticket runs


def test_a_message_during_building_cancels_the_ticket_before_the_next_one_starts(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    first = run(drafted(c, channel, ts))
    run(c.on_button(USER, channel, ts, eid(), Button.APPROVE, first))
    assert run(c.on_message(USER, channel, ts, eid())) is Reply.DRAFT
    second = run(c.on_draft(channel, ts, eid(), DRAFT, HEAD))
    run(c.on_button(USER, channel, ts, eid(), Button.APPROVE, second))
    assert builds.log == [("start", 1), ("cancel", 1), ("cancel", 1), ("start", 2)]
    assert builds.packages[1].ticket.base_commit == HEAD


def test_approving_a_new_revision_cancels_the_old_one_even_if_the_message_did_not(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    first = run(drafted(c, channel, ts))
    run(c.on_button(USER, channel, ts, eid(), Button.APPROVE, first))
    # The ticket ends without a PR, so the thread is back to drafting and nothing cancelled it.
    ThreadStore(conn).apply(channel, ts, eid(), ThreadEvent.BUILD_ESCALATED)
    second = run(c.on_draft(channel, ts, eid(), DRAFT, BASE))
    run(c.on_button(USER, channel, ts, eid(), Button.APPROVE, second))
    assert builds.log == [("start", 1), ("cancel", 1), ("start", 2)]


# Corrections


def test_a_correction_names_its_ticket_and_revision_and_holds_no_text(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    first = run(drafted(c, channel, ts))
    run(c.on_message(USER, channel, ts, eid()))  # a message on the draft awaiting approval
    second = run(c.on_draft(channel, ts, eid(), DRAFT, BASE))
    run(c.on_button(USER, channel, ts, eid(), Button.REVISE, second))
    rows = conn.execute(
        "select kind, ticket_id, spec_revision, thread_state, user_id from human_signals"
        " where channel = %s and thread_ts = %s order by seq",
        (channel, ts),
    ).fetchall()
    assert rows == [
        ("CORRECTION", ticket_id_for(channel, ts, first), 1, "AWAITING_APPROVAL", USER),
        ("REVISION", ticket_id_for(channel, ts, second), 2, "AWAITING_APPROVAL", USER),
    ]
    columns = {
        str(r[0])
        for r in conn.execute(
            "select column_name from information_schema.columns where table_name = 'human_signals'"
        )
    }
    assert not columns & {"text", "body", "message"}


def test_a_redelivered_correction_is_stored_once(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    run(drafted(c, channel, ts))
    delivery = eid()
    run(c.on_message(USER, channel, ts, delivery))
    run(c.on_message(USER, channel, ts, delivery))
    count = conn.execute(
        "select count(*) from human_signals where channel = %s and thread_ts = %s", (channel, ts)
    ).fetchone()
    assert count == (1,)


def test_signals_cannot_be_edited(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    builds, (channel, ts) = FakeBuilds(), thread()
    c = chat(conn, builds)
    run(drafted(c, channel, ts))
    run(c.on_message(USER, channel, ts, eid()))
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("update human_signals set user_id = 'someone else'")
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("truncate human_signals")


# Progress posts


def ticket_of(
    conn: psycopg.Connection[tuple[object, ...]], builds: FakeBuilds
) -> tuple[str, str, UUID]:
    channel, ts = thread()
    c = chat(conn, builds)
    run(drafted(c, channel, ts))
    run(c.on_button(USER, channel, ts, eid(), Button.APPROVE, 1))
    return channel, ts, ticket_id_for(channel, ts, 1)


def test_each_state_change_is_posted_once(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    channel, ts, ticket = ticket_of(conn, FakeBuilds())
    assert progress.record(conn, ticket, progress.Kind.BOX_STARTED, progress.box_started(0), 0)
    assert not progress.record(conn, ticket, progress.Kind.BOX_STARTED, progress.box_started(0), 0)
    assert progress.record(conn, ticket, progress.Kind.BOX_STARTED, progress.box_started(1), 1)
    sent: list[tuple[str, str, str]] = []
    assert progress.flush(conn, lambda c, t, x: sent.append((c, t, x))) >= 2
    mine = [post for post in sent if post[:2] == (channel, ts)]
    assert [post[2] for post in mine] == [
        "Build started (attempt 1).",
        "Build started (attempt 2).",
    ]
    assert progress.flush(conn, lambda c, t, x: sent.append((c, t, x))) == 0


def test_posts_wait_in_order_while_slack_is_down(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    _, _, ticket = ticket_of(conn, FakeBuilds())
    conn.execute("update progress_posts set posted_at = now() where posted_at is null")
    progress.record(conn, ticket, progress.Kind.BOX_STARTED, "first", 0)
    progress.record(conn, ticket, progress.Kind.GATE_PASSED, "second", 0)

    def down(channel: str, ts: str, text: str) -> None:
        raise ConnectionError("Slack is unreachable")

    assert progress.flush(conn, down) == 0
    sent: list[str] = []
    assert progress.flush(conn, lambda c, t, text: sent.append(text)) == 2
    assert sent == ["first", "second"]


def test_a_pr_moves_the_thread_and_an_escalation_hands_it_back(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    channel, ts, ticket = ticket_of(conn, FakeBuilds())
    store = ThreadStore(conn)
    progress.record(conn, ticket, progress.Kind.ESCALATED, progress.escalated())
    assert store.state(channel, ts) is ThreadState.DRAFTING
    channel, ts, ticket = ticket_of(conn, FakeBuilds())
    progress.record(conn, ticket, progress.Kind.PR_OPENED, progress.pr_opened("https://x/pull/1"))
    assert store.state(channel, ts) is ThreadState.IN_REVIEW


def test_messages_are_built_from_enums_and_numbers_only() -> None:
    assert progress.sent_back(0, Verdict.SEND_BACK, TestOutcome.FAIL) == (
        "Attempt 1 sent back: reviewer SEND_BACK, tests FAIL."
    )
    assert progress.gate_passed(12, 3400) == "Checks passed. 12 turns, 3400 tokens."
    with pytest.raises(ValueError):
        progress.pr_opened("javascript:alert(1)")


def test_a_post_for_an_unknown_ticket_is_refused(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    with pytest.raises(LookupError):
        progress.record(conn, uuid.uuid4(), progress.Kind.MERGED, progress.merged())


# GitHub outcomes

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def stamp(delta: timedelta = timedelta()) -> str:
    return (NOW + delta).isoformat().replace("+00:00", "Z")


def pull(
    ticket: UUID,
    number: int,
    *,
    head: str = HEAD,
    state: str = "open",
    merged_at: str | None = None,
    closed_at: str | None = None,
    body: str = "",
) -> dict[str, Any]:
    return {
        "number": number,
        "state": state,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "head": {"ref": f"ticket-{ticket}-r1", "sha": head},
        "created_at": stamp(),
        "updated_at": stamp(),
        "merged_at": merged_at,
        "closed_at": closed_at,
        "body": body,
    }


def delivery(event_pull: dict[str, Any], action: str, **extra: Any) -> dict[str, Any]:
    return {
        "action": action,
        "repository": {"full_name": REPO},
        "pull_request": event_pull,
        **extra,
    }


def kinds(conn: psycopg.Connection[tuple[object, ...]], number: int) -> list[str]:
    rows = conn.execute(
        "select kind from github_outcomes where repo = %s and pr_number = %s order by seq",
        (REPO, number),
    )
    return [str(r[0]) for r in rows]


def number() -> int:
    return uuid.uuid4().int % 10**9


def test_a_signature_is_checked_against_the_raw_body() -> None:
    body = b'{"action": "closed"}'
    good = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert verify_signature(b"s3cret", body, good)
    assert not verify_signature(b"other", body, good)
    assert not verify_signature(b"s3cret", body + b" ", good)
    assert not verify_signature(b"s3cret", body, None)
    assert not verify_signature(b"s3cret", body, good.removeprefix("sha256="))


def test_review_merge_and_the_thread_follow_from_deliveries(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = FakeBuilds()
    channel, ts, ticket = ticket_of(conn, builds)
    progress.record(conn, ticket, progress.Kind.PR_OPENED, progress.pr_opened("https://x/pull/1"))
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    opened = pull(ticket, n)
    assert run(events.handle("pull_request", delivery(opened, "opened"))) == 1
    review = {"id": 7, "state": "approved", "submitted_at": stamp()}
    assert (
        run(events.handle("pull_request_review", delivery(opened, "submitted", review=review)))
        == 1
    )
    merged = pull(ticket, n, state="closed", merged_at=stamp(), closed_at=stamp())
    assert run(events.handle("pull_request", delivery(merged, "closed"))) == 1
    assert kinds(conn, n) == ["OPENED", "REVIEW_APPROVED", "MERGED"]
    assert ThreadStore(conn).state(channel, ts) is ThreadState.DONE
    assert builds.merged_calls[0][:2] == (ticket, 1)


def test_a_close_without_a_merge_abandons_the_thread(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = FakeBuilds()
    channel, ts, ticket = ticket_of(conn, builds)
    progress.record(conn, ticket, progress.Kind.PR_OPENED, progress.pr_opened("https://x/pull/1"))
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    closed = pull(ticket, n, state="closed", closed_at=stamp())
    run(events.handle("pull_request", delivery(closed, "closed")))
    assert kinds(conn, n)[-1] == "CLOSED"
    assert ThreadStore(conn).state(channel, ts) is ThreadState.ABANDONED
    assert builds.merged_calls == []


def test_a_delivery_twice_adds_nothing(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    builds = FakeBuilds()
    _, _, ticket = ticket_of(conn, builds)
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    merged = delivery(pull(ticket, n, state="closed", merged_at=stamp()), "closed")
    assert run(events.handle("pull_request", merged)) == 2
    assert run(events.handle("pull_request", merged)) == 0


def test_other_pull_requests_and_repositories_are_ignored(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = FakeBuilds()
    _, _, ticket = ticket_of(conn, builds)
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    foreign = pull(ticket, n)
    foreign["head"]["ref"] = "feature/something"
    assert run(events.handle("pull_request", delivery(foreign, "opened"))) == 0
    unknown = pull(uuid.uuid4(), n)
    assert run(events.handle("pull_request", delivery(unknown, "opened"))) == 0
    elsewhere = {**delivery(pull(ticket, n), "opened"), "repository": {"full_name": "x/y"}}
    assert run(events.handle("pull_request", elsewhere)) == 0
    assert kinds(conn, n) == []


def test_a_merge_with_a_human_commit_is_not_the_agents_alone(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = FakeBuilds()
    _, _, ticket = ticket_of(conn, builds)
    session = uuid.uuid4()
    outcomes.record_gate(
        conn, session, ticket_id=ticket, spec_revision=1, gate_passed=True, send_backs=0
    )
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    run(events.handle("pull_request", delivery(pull(ticket, n), "opened")))
    merged = pull(ticket, n, head=HUMAN_HEAD, state="closed", merged_at=stamp())
    run(events.handle("pull_request", delivery(merged, "closed")))
    row = conn.execute(
        "select merged, human_commits, pr_head_sha from session_outcomes where session_id = %s",
        (session,),
    ).fetchone()
    assert row == (True, True, HEAD)


def test_a_revert_within_14_days_is_recorded_on_the_merged_pr(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = FakeBuilds()
    _, _, ticket = ticket_of(conn, builds)
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    merged = pull(ticket, n, state="closed", merged_at=stamp(-timedelta(days=3)))
    run(events.handle("pull_request", delivery(merged, "closed")))
    revert = {**pull(ticket, n + 1), "head": {"ref": "revert-it", "sha": HEAD}}
    revert["body"] = f"Reverts {REPO}#{n}"
    assert run(events.handle("pull_request", delivery(revert, "opened"))) == 1
    assert kinds(conn, n)[-1] == "REVERTED"
    late = {**revert, "number": n + 2, "created_at": stamp(timedelta(days=30))}
    late["body"] = f"Reverts {REPO}#{n}"
    assert run(events.handle("pull_request", delivery(late, "opened"))) == 0


def test_reconcile_finds_what_no_delivery_brought(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = FakeBuilds()
    channel, ts, ticket = ticket_of(conn, builds)
    progress.record(conn, ticket, progress.Kind.PR_OPENED, progress.pr_opened("https://x/pull/1"))
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    merged = pull(ticket, n, state="closed", merged_at=stamp())
    review = {"id": 9, "state": "CHANGES_REQUESTED", "submitted_at": stamp()}

    def api(method: str, path: str, token: str, body: dict[str, Any] | None) -> Any:
        assert method == "GET" and token == "t"
        return [review] if path.endswith("/reviews") else [merged]

    # The webhooks for this pull request never arrived.
    assert run(events.reconcile(api, "t")) == 3
    assert kinds(conn, n) == ["OPENED", "MERGED", "REVIEW_CHANGES_REQUESTED"]
    assert ThreadStore(conn).state(channel, ts) is ThreadState.DONE
    assert builds.merged_calls and run(events.reconcile(api, "t")) == 0


def test_outcomes_cannot_be_edited(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    builds = FakeBuilds()
    _, _, ticket = ticket_of(conn, builds)
    events, n = GitHubEvents(conn, builds, repo=REPO), number()
    run(events.handle("pull_request", delivery(pull(ticket, n), "opened")))
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("update github_outcomes set kind = 'MERGED'")
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("delete from thread_drafts")
