"""One Slack thread is one spec, and where it stands is a state in Postgres.

`transition` is the whole rulebook: a pure map from (state, event) to the next state, and every
pair it does not list is a rejection that changes nothing. `ThreadStore` applies an event to a
thread's row and appends it to the log in one transaction, so a restart reads the state back and
an event Slack delivers twice is applied once.
"""

from collections.abc import Iterable
from enum import StrEnum

import psycopg

from damascus.contracts import Frozen


class ThreadState(StrEnum):
    DRAFTING = "DRAFTING"  # the spec agent is writing, or rewriting, the spec
    AWAITING_APPROVAL = "AWAITING_APPROVAL"  # a draft is posted; only the human's button moves on
    BUILDING = "BUILDING"  # an approved ticket is running
    IN_REVIEW = "IN_REVIEW"  # a pull request is open
    DONE = "DONE"
    ABANDONED = "ABANDONED"


class ThreadEvent(StrEnum):
    THREAD_OPENED = "THREAD_OPENED"  # the first message of a thread
    SPEC_DRAFTED = "SPEC_DRAFTED"  # the spec agent posted a draft
    SPEC_REVISED = "SPEC_REVISED"  # the human asked for a change, by message or by button
    APPROVED = "APPROVED"  # the human pressed approve
    BUILD_ESCALATED = "BUILD_ESCALATED"  # the ticket ended without a PR and is back with the human
    PR_OPENED = "PR_OPENED"
    PR_MERGED = "PR_MERGED"
    PR_CLOSED = "PR_CLOSED"  # closed without a merge
    THREAD_ABANDONED = "THREAD_ABANDONED"  # the human gave the spec up


S = ThreadState
E = ThreadEvent

_ABANDONABLE = (S.DRAFTING, S.AWAITING_APPROVAL, S.BUILDING, S.IN_REVIEW)

TRANSITIONS: dict[tuple[ThreadState, ThreadEvent], ThreadState] = {
    (S.DRAFTING, E.SPEC_DRAFTED): S.AWAITING_APPROVAL,
    (S.AWAITING_APPROVAL, E.SPEC_REVISED): S.DRAFTING,
    (S.AWAITING_APPROVAL, E.APPROVED): S.BUILDING,
    # A change asked for while a ticket runs or a PR is open starts a new draft, and so a new
    # ticket once approved; the running ticket is never edited.
    (S.BUILDING, E.SPEC_REVISED): S.DRAFTING,
    (S.IN_REVIEW, E.SPEC_REVISED): S.DRAFTING,
    (S.BUILDING, E.BUILD_ESCALATED): S.DRAFTING,
    (S.BUILDING, E.PR_OPENED): S.IN_REVIEW,
    (S.IN_REVIEW, E.PR_MERGED): S.DONE,
    (S.IN_REVIEW, E.PR_CLOSED): S.ABANDONED,
    **{(state, E.THREAD_ABANDONED): S.ABANDONED for state in _ABANDONABLE},
}


def transition(state: ThreadState | None, event: ThreadEvent) -> ThreadState | None:
    """The state after `event`, or None if the event is rejected. `state` is None before the
    thread is opened, and only THREAD_OPENED is accepted then."""
    if state is None:
        return S.DRAFTING if event is E.THREAD_OPENED else None
    return TRANSITIONS.get((state, event))


def replay(events: Iterable[ThreadEvent]) -> ThreadState | None:
    """The state a thread is in after `events`, skipping the ones rejected."""
    state = None
    for event in events:
        state = transition(state, event) or state
    return state


class Outcome(StrEnum):
    APPLIED = "APPLIED"
    DUPLICATE = "DUPLICATE"  # this event id was applied before
    REJECTED = "REJECTED"  # the thread's state has no transition for this event


class Result(Frozen):
    outcome: Outcome
    state: ThreadState | None  # the thread's state afterwards; None if it was never opened


class ThreadStore:
    """Thread states in Postgres, keyed by (channel id, thread timestamp)."""

    def __init__(self, conn: psycopg.Connection[tuple[object, ...]]) -> None:
        self._conn = conn

    def apply(self, channel: str, thread_ts: str, event_id: str, event: ThreadEvent) -> Result:
        """Apply `event` to the thread once, however often `event_id` is delivered.

        Every delivery is logged, applied or not, so one that was rejected is a duplicate when it
        comes again. The thread is locked for the transaction, so two deliveries for one thread
        are handled one after the other and each sees the state the other left.
        """
        with self._conn.transaction():
            self._conn.execute(
                "select pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (channel, thread_ts)
            )
            state = self._state(channel, thread_ts)
            if self._conn.execute(
                "select 1 from thread_events"
                " where channel = %s and thread_ts = %s and event_id = %s",
                (channel, thread_ts, event_id),
            ).fetchone():
                return Result(outcome=Outcome.DUPLICATE, state=state)
            after = transition(state, event)
            self._conn.execute(
                "insert into thread_events (event_id, channel, thread_ts, event, applied)"
                " values (%s, %s, %s, %s, %s)",
                (event_id, channel, thread_ts, event.value, after is not None),
            )
            if after is None:
                return Result(outcome=Outcome.REJECTED, state=state)
            self._conn.execute(
                "insert into threads (channel, thread_ts, state) values (%s, %s, %s)"
                " on conflict (channel, thread_ts) do update set state = excluded.state,"
                " updated_at = now()",
                (channel, thread_ts, after.value),
            )
            return Result(outcome=Outcome.APPLIED, state=after)

    def state(self, channel: str, thread_ts: str) -> ThreadState | None:
        with self._conn.transaction():
            return self._state(channel, thread_ts)

    def log(self, channel: str, thread_ts: str) -> list[ThreadEvent]:
        """The events applied to the thread, oldest first."""
        with self._conn.transaction():
            rows = self._conn.execute(
                "select event from thread_events"
                " where channel = %s and thread_ts = %s and applied order by seq",
                (channel, thread_ts),
            )
            return [ThreadEvent(str(row[0])) for row in rows]

    def _state(self, channel: str, thread_ts: str) -> ThreadState | None:
        row = self._conn.execute(
            "select state from threads where channel = %s and thread_ts = %s",
            (channel, thread_ts),
        ).fetchone()
        return ThreadState(str(row[0])) if row else None
