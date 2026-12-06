"""What the thread is told about a ticket, one message per state change.

`record` writes the message the orchestrator owes the thread into `progress_posts`; `flush` sends
what Slack has not yet accepted, oldest first, and stops at the first failure so the thread is
told things in order and a Slack outage only delays them. The table's unique key (ticket, kind,
attempt) is what makes a retried activity or a replayed workflow post once.

A message is built here from enums and numbers the orchestrator itself produced, never from text
a box or the model wrote; the one string that goes in is the pull request's address, which the PR
writer got from GitHub. A few kinds also move the thread's state, so the state and the post come
from the same fact: the ticket opened a PR, or ended without one and is back with the human.
"""

import logging
from collections.abc import Callable
from enum import StrEnum
from uuid import UUID

import psycopg

from damascus.gate import TestOutcome, Verdict
from damascus.threads import ThreadEvent, ThreadStore

log = logging.getLogger(__name__)

type Conn = psycopg.Connection[tuple[object, ...]]
type Post = Callable[[str, str, str], None]  # channel, thread timestamp, text; raises on failure


class Kind(StrEnum):
    BOX_STARTED = "BOX_STARTED"
    SENT_BACK = "SENT_BACK"
    ESCALATED = "ESCALATED"
    ABORTED = "ABORTED"
    GATE_PASSED = "GATE_PASSED"
    PR_OPENED = "PR_OPENED"
    MERGED = "MERGED"


def box_started(attempt: int) -> str:
    return f"Build started (attempt {attempt + 1})."


def sent_back(attempt: int, review: Verdict, tests: TestOutcome) -> str:
    return f"Attempt {attempt + 1} sent back: reviewer {review.value}, tests {tests.value}."


def escalated() -> str:
    return "Sent back too many times. The spec is back with you."


def aborted() -> str:
    return "Stopped without a pull request. The spec is back with you."


def gate_passed(turns: int, tokens: int) -> str:
    return f"Checks passed. {turns} turns, {tokens} tokens."


def pr_opened(url: str) -> str:
    if not url.startswith("https://"):
        raise ValueError("a pull request address is an https URL")
    return f"Pull request opened: {url}"


def merged() -> str:
    return "Merged."


# The thread event a kind stands for, where it stands for one.
_MOVES = {
    Kind.PR_OPENED: ThreadEvent.PR_OPENED,
    Kind.ESCALATED: ThreadEvent.BUILD_ESCALATED,
    Kind.ABORTED: ThreadEvent.BUILD_ESCALATED,
}


def record(conn: Conn, ticket_id: UUID, kind: Kind, text: str, attempt: int = 0) -> bool:
    """Store the post once and apply the thread move that goes with it; False if it was stored
    before. The ticket must be one a thread produced."""
    with conn.transaction():
        row = conn.execute(
            "select channel, thread_ts from thread_drafts where ticket_id = %s", (ticket_id,)
        ).fetchone()
        if row is None:
            raise LookupError(f"no thread produced ticket {ticket_id}")
        channel, thread_ts = str(row[0]), str(row[1])
        first = conn.execute(
            "insert into progress_posts (ticket_id, kind, attempt, text)"
            " values (%s, %s, %s, %s) on conflict do nothing",
            (ticket_id, kind.value, attempt, text),
        ).rowcount
        move = _MOVES.get(kind)
        if first and move is not None:
            ThreadStore(conn).apply(channel, thread_ts, f"{ticket_id}:{kind.value}", move)
        return bool(first)


def flush(conn: Conn, post: Post) -> int:
    """Send the posts Slack has not accepted yet, oldest first; the number sent.

    Stops at the first post that fails, logs it, and leaves it and everything after it for the
    next call. A post sent just before a crash is sent again, since Slack's acceptance and our
    record of it cannot be one transaction.
    """
    sent = 0
    while True:
        with conn.transaction():
            row = conn.execute(
                "select p.seq, d.channel, d.thread_ts, p.text from progress_posts p"
                " join thread_drafts d using (ticket_id) where p.posted_at is null"
                " order by p.seq limit 1 for update of p skip locked"
            ).fetchone()
            if row is None:
                return sent
            seq, channel, thread_ts, text = row
            try:
                post(str(channel), str(thread_ts), str(text))
            except Exception:
                log.exception("Slack did not accept a progress post; it stays queued")
                return sent
            conn.execute("update progress_posts set posted_at = now() where seq = %s", (seq,))
            sent += 1
