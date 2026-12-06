"""Outcome rows tie a session to its ticket and say whether a human touched the merged work."""

from collections.abc import Generator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from pg_env import cluster
from psycopg import errors

from damascus import db, outcomes

type Conn = psycopg.Connection[tuple[object, ...]]

OPENED = "a" * 40
PUSHED_BY_A_HUMAN = "b" * 40


@pytest.fixture(scope="module")
def conn() -> Generator[Conn]:
    with cluster() as url, psycopg.connect(url, autocommit=True) as connection:
        db.migrate(connection)
        yield connection


@pytest.fixture(autouse=True)
def as_orchestrator(conn: Conn) -> Generator[None]:
    conn.execute("set role memory_orchestrator")
    yield
    conn.execute("reset role")


def gated(conn: Conn, *, gate_passed: bool = True, send_backs: int = 0) -> UUID:
    session_id = uuid4()
    outcomes.record_gate(
        conn,
        session_id,
        ticket_id=uuid4(),
        spec_revision=1,
        gate_passed=gate_passed,
        send_backs=send_backs,
    )
    return session_id


def row(conn: Conn, session_id: UUID) -> dict[str, Any]:
    cursor = conn.execute(
        "select ticket_id, spec_revision, gate_passed, merged, human_commits, send_backs,"
        " qualifies_for_trust, success from session_outcomes where session_id = %s",
        (session_id,),
    )
    names = [column.name for column in cursor.description or []]
    return dict(zip(names, cursor.fetchone() or (), strict=True))


def test_a_gate_result_is_stored_with_its_ticket_and_revision(conn: Conn) -> None:
    session_id = gated(conn, send_backs=2)
    stored = row(conn, session_id)
    assert stored["gate_passed"] is True
    assert stored["send_backs"] == 2
    assert stored["spec_revision"] == 1
    assert isinstance(stored["ticket_id"], UUID)
    assert stored["merged"] is False
    assert stored["qualifies_for_trust"] is False


def test_storing_a_gate_result_twice_keeps_the_first(conn: Conn) -> None:
    session_id = gated(conn, gate_passed=False)
    outcomes.record_gate(
        conn, session_id, ticket_id=uuid4(), spec_revision=9, gate_passed=True, send_backs=7
    )
    stored = row(conn, session_id)
    assert (stored["gate_passed"], stored["spec_revision"], stored["send_backs"]) == (False, 1, 0)


def test_a_row_cannot_be_written_without_its_ticket(conn: Conn) -> None:
    with pytest.raises(errors.CheckViolation):
        conn.execute("insert into session_outcomes (session_id) values (%s)", (uuid4(),))


def test_a_merge_of_the_head_that_was_opened_is_the_agents_alone(conn: Conn) -> None:
    session_id = gated(conn)
    outcomes.record_pr_opened(conn, session_id, OPENED)
    outcomes.record_merge(conn, session_id, merged_head=OPENED)
    stored = row(conn, session_id)
    assert (stored["merged"], stored["human_commits"], stored["success"]) == (True, False, True)
    assert stored["qualifies_for_trust"] is True


def test_a_merge_of_another_head_counts_the_humans_commits(conn: Conn) -> None:
    session_id = gated(conn)
    outcomes.record_pr_opened(conn, session_id, OPENED)
    outcomes.record_merge(conn, session_id, merged_head=PUSHED_BY_A_HUMAN)
    stored = row(conn, session_id)
    assert (stored["merged"], stored["human_commits"], stored["success"]) == (True, True, False)
    assert stored["qualifies_for_trust"] is False


def test_a_merge_with_no_recorded_head_is_unknown_and_never_qualifies(conn: Conn) -> None:
    session_id = gated(conn)
    outcomes.record_merge(conn, session_id, merged_head=OPENED)
    stored = row(conn, session_id)
    assert (stored["merged"], stored["human_commits"], stored["success"]) == (True, None, None)
    assert stored["qualifies_for_trust"] is False


def test_a_gate_that_did_not_pass_never_qualifies_however_it_merged(conn: Conn) -> None:
    session_id = gated(conn, gate_passed=False)
    outcomes.record_pr_opened(conn, session_id, OPENED)
    outcomes.record_merge(conn, session_id, merged_head=OPENED)
    assert row(conn, session_id)["qualifies_for_trust"] is False


def test_the_head_that_was_opened_is_recorded_once(conn: Conn) -> None:
    session_id = gated(conn)
    outcomes.record_pr_opened(conn, session_id, OPENED)
    outcomes.record_pr_opened(
        conn, session_id, PUSHED_BY_A_HUMAN
    )  # a later push is not the opening
    outcomes.record_merge(conn, session_id, merged_head=OPENED)
    assert row(conn, session_id)["human_commits"] is False


def test_an_outcome_that_was_never_gated_cannot_be_merged_or_opened(conn: Conn) -> None:
    with pytest.raises(LookupError):
        outcomes.record_merge(conn, uuid4(), merged_head=OPENED)
    with pytest.raises(LookupError):
        outcomes.record_pr_opened(conn, uuid4(), OPENED)
    with pytest.raises(LookupError):
        outcomes.record_correction(conn, uuid4())


def test_each_correction_in_the_thread_is_counted(conn: Conn) -> None:
    session_id = gated(conn)
    for _ in range(3):
        outcomes.record_correction(conn, session_id)
    cursor = conn.execute(
        "select user_corrections from session_outcomes where session_id = %s", (session_id,)
    )
    assert cursor.fetchone() == (3,)


def test_a_trusted_learning_can_rest_only_on_an_outcome_the_agent_earned(conn: Conn) -> None:
    earned = gated(conn)
    outcomes.record_pr_opened(conn, earned, OPENED)
    outcomes.record_merge(conn, earned, merged_head=OPENED)
    fixed_up = gated(conn)
    outcomes.record_pr_opened(conn, fixed_up, OPENED)
    outcomes.record_merge(conn, fixed_up, merged_head=PUSHED_BY_A_HUMAN)
    body = "Run the full suite before submitting."
    insert = (
        "insert into learnings (id, project_id, scope, kind, body, version, provenance,"
        " merged_outcome_id, confirmed_body_hash) values (%s, 'p', 's', 'k', %s, 1, 'TRUSTED',"
        " %s, encode(sha256(convert_to(%s, 'UTF8')), 'hex'))"
    )
    conn.execute(insert, (uuid4(), body, earned, body))
    with pytest.raises(errors.ForeignKeyViolation):
        conn.execute(insert, (uuid4(), body, fixed_up, body))


class FakeApi:
    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, method: str, path: str, token: str, body: dict[str, Any] | None) -> Any:
        self.calls.append((method, path, token))
        return self.answer


def test_the_head_of_a_pull_request_is_read_from_github() -> None:
    api = FakeApi({"number": 12, "head": {"sha": OPENED}, "merged": False})
    assert outcomes.pull_request_head(api, "token", "me/repo", 12) == OPENED
    assert api.calls == [("GET", "/repos/me/repo/pulls/12", "token")]
