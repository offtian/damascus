import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from threading import Barrier

import psycopg
import pytest
from hypothesis import given, settings, strategies as st
from pg_env import cluster

from damascus import db
from damascus.threads import (
    TRANSITIONS,
    Outcome,
    ThreadEvent,
    ThreadState,
    ThreadStore,
    replay,
    transition,
)

S = ThreadState
E = ThreadEvent
TERMINAL = (S.DONE, S.ABANDONED)
CHANNEL = "C123"


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with cluster() as url:
        with psycopg.connect(url) as conn:
            db.migrate(conn)
        yield url


def fresh_ts() -> str:
    return uuid.uuid4().hex


def apply(store: ThreadStore, ts: str, *events: ThreadEvent) -> None:
    for event in events:
        store.apply(CHANNEL, ts, uuid.uuid4().hex, event)


# The rulebook


def test_every_pair_is_a_transition_or_a_rejection() -> None:
    for state, event in product([None, *S], E):
        after = transition(state, event)
        if state is not None and (state, event) in TRANSITIONS:
            assert after is TRANSITIONS[state, event]
        else:
            assert after is (S.DRAFTING if state is None and event is E.THREAD_OPENED else None)


def test_only_opening_starts_a_thread() -> None:
    assert [event for event in E if transition(None, event) is not None] == [E.THREAD_OPENED]
    assert all(transition(state, E.THREAD_OPENED) is None for state in S)


def test_the_happy_path_ends_done() -> None:
    assert (
        replay([E.THREAD_OPENED, E.SPEC_DRAFTED, E.APPROVED, E.PR_OPENED, E.PR_MERGED]) is S.DONE
    )


def test_a_message_during_building_goes_back_to_drafting() -> None:
    events = [E.THREAD_OPENED, E.SPEC_DRAFTED, E.APPROVED, E.SPEC_REVISED]
    assert replay(events) is S.DRAFTING


def test_every_live_state_can_be_abandoned_and_nothing_leaves_a_terminal_one() -> None:
    live = [state for state in S if state not in TERMINAL]
    assert all(transition(state, E.THREAD_ABANDONED) is S.ABANDONED for state in live)
    assert all(transition(state, event) is None for state in TERMINAL for event in E)


@given(st.lists(st.sampled_from(E)))
def test_no_sequence_leaves_the_enum_or_a_terminal_state(events: list[ThreadEvent]) -> None:
    state = None
    for event in events:
        after = transition(state, event)
        assert after is None or after in S
        if state in TERMINAL:
            assert after is None
        state = after or state
    assert state is None or state in S


# The store


def test_a_new_store_on_a_new_connection_resumes_the_thread(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        apply(store, ts, E.THREAD_OPENED, E.SPEC_DRAFTED, E.APPROVED)
        assert store.state(CHANNEL, ts) is S.BUILDING
    del store
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        assert store.state(CHANNEL, ts) is S.BUILDING
        apply(store, ts, E.PR_OPENED)
        assert store.state(CHANNEL, ts) is S.IN_REVIEW


RESUME = """
import sys
from damascus import db
from damascus.threads import ThreadEvent, ThreadStore
conn = db.connect()
store = ThreadStore(conn)
channel, ts = sys.argv[1:]
print(store.state(channel, ts))
store.apply(channel, ts, ts + "-pr", ThreadEvent.PR_OPENED)
print(store.state(channel, ts))
"""


def test_a_separate_process_resumes_the_thread(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        apply(ThreadStore(conn), ts, E.THREAD_OPENED, E.SPEC_DRAFTED, E.APPROVED)
    src = str(Path(__file__).parent.parent / "src")
    env = {**os.environ, "DAMASCUS_DATABASE_URL": postgres_url, "PYTHONPATH": src}
    out = subprocess.run(
        [sys.executable, "-c", RESUME, CHANNEL, ts],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert out.split() == ["BUILDING", "IN_REVIEW"]
    with psycopg.connect(postgres_url) as conn:
        assert ThreadStore(conn).state(CHANNEL, ts) is S.IN_REVIEW


def test_a_rejected_event_changes_nothing_and_is_not_logged(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        assert store.apply(CHANNEL, ts, ts + "a", E.APPROVED).outcome is Outcome.REJECTED
        assert store.state(CHANNEL, ts) is None
        apply(store, ts, E.THREAD_OPENED)
        result = store.apply(CHANNEL, ts, ts + "b", E.PR_MERGED)
        assert (result.outcome, result.state) == (Outcome.REJECTED, S.DRAFTING)
        assert store.log(CHANNEL, ts) == [E.THREAD_OPENED]


def test_a_redelivered_event_is_applied_once(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        assert store.apply(CHANNEL, ts, ts + "1", E.THREAD_OPENED).outcome is Outcome.APPLIED
        assert store.apply(CHANNEL, ts, ts + "2", E.SPEC_DRAFTED).outcome is Outcome.APPLIED
        for event_id, event in ((ts + "2", E.SPEC_DRAFTED), (ts + "1", E.THREAD_OPENED)):
            result = store.apply(CHANNEL, ts, event_id, event)
            assert (result.outcome, result.state) == (Outcome.DUPLICATE, S.AWAITING_APPROVAL)
        assert store.log(CHANNEL, ts) == [E.THREAD_OPENED, E.SPEC_DRAFTED]


def test_the_same_timestamp_in_two_channels_is_two_threads(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        store.apply("C1", ts, ts + "1", E.THREAD_OPENED)
        assert store.state("C1", ts) is S.DRAFTING
        assert store.state("C2", ts) is None


def concurrently(url: str, ts: str, deliveries: list[tuple[str, ThreadEvent]]) -> list[Outcome]:
    barrier = Barrier(len(deliveries))

    def deliver(delivery: tuple[str, ThreadEvent]) -> Outcome:
        with psycopg.connect(url) as conn:
            barrier.wait()
            return ThreadStore(conn).apply(CHANNEL, ts, *delivery).outcome

    with ThreadPoolExecutor(len(deliveries)) as pool:
        return list(pool.map(deliver, deliveries))


def test_concurrent_deliveries_of_one_event_apply_it_once(postgres_url: str) -> None:
    for _ in range(5):
        ts = fresh_ts()
        outcomes = concurrently(postgres_url, ts, [(ts + "id", E.THREAD_OPENED)] * 2)
        assert sorted(outcomes) == [Outcome.APPLIED, Outcome.DUPLICATE]


def test_concurrent_events_from_one_state_apply_only_one(postgres_url: str) -> None:
    for _ in range(5):
        ts = fresh_ts()
        with psycopg.connect(postgres_url) as conn:
            apply(ThreadStore(conn), ts, E.THREAD_OPENED)
        outcomes = concurrently(
            postgres_url, ts, [(ts + "a", E.SPEC_DRAFTED), (ts + "b", E.SPEC_DRAFTED)]
        )
        assert sorted(outcomes) == [Outcome.APPLIED, Outcome.REJECTED]


@settings(max_examples=30, deadline=None)
@given(st.lists(st.sampled_from(E), max_size=12))
def test_the_stored_state_is_the_replay_of_the_log(
    postgres_url: str, events: list[ThreadEvent]
) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        apply(ThreadStore(conn), ts, *events)
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        log = store.log(CHANNEL, ts)
        assert store.state(CHANNEL, ts) is replay(events)
        assert replay(log) is replay(events)
        assert all(transition(replay(log[:i]), event) for i, event in enumerate(log))


def test_the_event_log_cannot_be_edited(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        apply(ThreadStore(conn), ts, E.THREAD_OPENED)
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("delete from thread_events where thread_ts = %s", (ts,))


def test_a_rejected_event_is_not_applied_when_it_is_delivered_again(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        apply(store, ts, E.THREAD_OPENED, E.SPEC_DRAFTED, E.SPEC_REVISED)
        # An approval of the first draft arrives after the user asked for a change.
        assert store.apply(CHANNEL, ts, ts + "ok", E.APPROVED).outcome is Outcome.REJECTED
        apply(store, ts, E.SPEC_DRAFTED)  # the second draft is now waiting
        again = store.apply(CHANNEL, ts, ts + "ok", E.APPROVED)
        assert (again.outcome, again.state) == (Outcome.DUPLICATE, S.AWAITING_APPROVAL)
        assert store.log(CHANNEL, ts) == [
            E.THREAD_OPENED,
            E.SPEC_DRAFTED,
            E.SPEC_REVISED,
            E.SPEC_DRAFTED,
        ]


def test_an_event_id_only_has_to_be_unique_within_its_thread(postgres_url: str) -> None:
    first, second = fresh_ts(), fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        store = ThreadStore(conn)
        for ts in (first, second):
            assert store.apply(CHANNEL, ts, "shared", E.THREAD_OPENED).outcome is Outcome.APPLIED
            assert store.state(CHANNEL, ts) is S.DRAFTING


def test_one_event_id_delivered_to_two_threads_at_once_applies_in_both(postgres_url: str) -> None:
    threads = [fresh_ts(), fresh_ts()]
    barrier = Barrier(2)

    def deliver(ts: str) -> Outcome:
        with psycopg.connect(postgres_url) as conn:
            barrier.wait()
            return ThreadStore(conn).apply(CHANNEL, ts, "shared-at-once", E.THREAD_OPENED).outcome

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(deliver, threads)) == [Outcome.APPLIED, Outcome.APPLIED]


def test_the_event_log_cannot_be_emptied(postgres_url: str) -> None:
    with psycopg.connect(postgres_url) as conn:
        apply(ThreadStore(conn), fresh_ts(), E.THREAD_OPENED)
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("truncate thread_events")


def test_a_thread_row_cannot_be_deleted_or_emptied(postgres_url: str) -> None:
    ts = fresh_ts()
    with psycopg.connect(postgres_url) as conn:
        apply(ThreadStore(conn), ts, E.THREAD_OPENED, E.SPEC_DRAFTED)
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("delete from threads where thread_ts = %s", (ts,))
    with psycopg.connect(postgres_url) as conn, pytest.raises(psycopg.errors.RaiseException):
        conn.execute("truncate threads")
    with psycopg.connect(postgres_url) as conn:
        assert ThreadStore(conn).state(CHANNEL, ts) is S.AWAITING_APPROVAL
