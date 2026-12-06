"""The memory schema holds the trust rule itself: what the database accepts, not what code asks."""

import hashlib
from collections.abc import Generator, Mapping
from uuid import UUID, uuid4

import psycopg
import pytest
from pg_env import cluster
from psycopg import errors, sql

from damascus import db

type Conn = psycopg.Connection[tuple[object, ...]]

BODY = "Run the full suite before submitting."
HASH = hashlib.sha256(BODY.encode()).hexdigest()
WRONG_HASH = "0" * 64

WORKER = "memory_extractor"  # the extractor and the guards
ORCHESTRATOR = "memory_orchestrator"
RECALL = "memory_recall"

CONFIRMED_BY_HUMAN = {"provenance": "HUMAN", "confirmed_by": "ollie", "confirmed_body_hash": HASH}


@pytest.fixture(scope="module")
def conn() -> Generator[Conn]:
    with cluster() as url, psycopg.connect(url, autocommit=True) as connection:
        db.migrate(connection)
        yield connection


@pytest.fixture(autouse=True)
def back_to_owner(conn: Conn) -> Generator[None]:
    yield
    conn.execute("reset role")


def insert_learning(conn: Conn, extra: Mapping[str, object] | None = None) -> UUID:
    """Insert one learning as the current role and return its id. It starts as a candidate."""
    learning_id = uuid4()
    row: dict[str, object] = {
        "id": learning_id,
        "project_id": "damascus",
        "scope": "repo",
        "kind": "lesson",
        "body": BODY,
        "version": 1,
        **(extra or {}),
    }
    query = sql.SQL("insert into learnings ({}) values ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, row)),
        sql.SQL(", ").join(sql.Placeholder() * len(row)),
    )
    conn.execute(query, list(row.values()))
    return learning_id


def move(conn: Conn, learning_id: UUID, to_status: str) -> None:
    """Record a transition as the current role; it is what sets a learning's status."""
    conn.execute(
        "insert into learning_transitions (learning_id, to_status, actor) values (%s, %s, 'test')",
        (learning_id, to_status),
    )


def status_of(conn: Conn, learning_id: UUID) -> object:
    row = conn.execute("select status from learnings where id = %s", (learning_id,))
    return row.fetchone()


def add_outcome(conn: Conn, **flags: bool | None) -> UUID:
    """Record a session outcome; by default it passed the gate and merged with no human commits."""
    session = uuid4()
    values = {"gate_passed": True, "merged": True, "human_commits": False} | flags
    conn.execute(
        "insert into session_outcomes (session_id, success, gate_passed, merged, human_commits)"
        " values (%s, true, %s, %s, %s)",
        (session, values["gate_passed"], values["merged"], values["human_commits"]),
    )
    return session


def test_migrating_again_applies_nothing(conn: Conn) -> None:
    assert db.migrate(conn) == []


def test_a_learning_the_extractor_writes_is_untrusted_and_a_candidate(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn)
    conn.execute("reset role")
    row = conn.execute("select provenance from learnings where id = %s", (learning_id,))
    assert row.fetchone() == ("UNTRUSTED",)
    assert status_of(conn, learning_id) == ("candidate",)


def test_the_extractor_cannot_write_the_class_its_evidence_or_the_status(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    evidence: dict[str, object] = {
        "provenance": "TRUSTED",
        "merged_outcome_id": uuid4(),
        "confirmed_by": "ollie",
        "confirmed_body_hash": HASH,
        "status": "active",
    }
    for column, value in evidence.items():
        with pytest.raises(errors.InsufficientPrivilege):
            insert_learning(conn, {column: value})
    learning_id = insert_learning(conn)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update learnings set provenance = 'TRUSTED' where id = %s", (learning_id,))
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update learnings set body = 'other' where id = %s", (learning_id,))


def test_nobody_but_a_transition_sets_a_status(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    with pytest.raises(errors.InsufficientPrivilege):
        insert_learning(conn, {"status": "active"})
    learning_id = insert_learning(conn)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update learnings set status = 'active' where id = %s", (learning_id,))
    move(conn, learning_id, "active")
    assert status_of(conn, learning_id) == ("active",)


def test_a_human_confirmed_learning_needs_the_confirmer_and_the_exact_text(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    insert_learning(conn, CONFIRMED_BY_HUMAN)
    for wrong in (
        {"confirmed_by": None},
        {"confirmed_by": ""},
        {"confirmed_by": "  "},
        {"confirmed_body_hash": WRONG_HASH},
        {"confirmed_body_hash": None},
    ):
        with pytest.raises(errors.CheckViolation):
            insert_learning(conn, CONFIRMED_BY_HUMAN | wrong)


def test_a_learning_has_text(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    empty = hashlib.sha256(b"").hexdigest()
    for body in ("", "   "):
        with pytest.raises(errors.CheckViolation):
            insert_learning(conn, {"body": body})
        with pytest.raises(errors.CheckViolation):
            insert_learning(
                conn, CONFIRMED_BY_HUMAN | {"body": body, "confirmed_body_hash": empty}
            )


def test_a_trusted_learning_needs_an_outcome_that_passed_the_gate_and_merged_untouched(
    conn: Conn,
) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    good = add_outcome(conn)
    trusted = {"provenance": "TRUSTED", "merged_outcome_id": good, "confirmed_body_hash": HASH}
    insert_learning(conn, trusted)
    with pytest.raises(errors.CheckViolation):  # no outcome
        insert_learning(conn, trusted | {"merged_outcome_id": None})
    with pytest.raises(errors.ForeignKeyViolation):  # an outcome that does not exist
        insert_learning(conn, trusted | {"merged_outcome_id": uuid4()})
    with pytest.raises(errors.CheckViolation):  # text that was not the text approved
        insert_learning(conn, trusted | {"confirmed_body_hash": WRONG_HASH})
    with pytest.raises(errors.CheckViolation):  # no hash at all
        insert_learning(conn, trusted | {"confirmed_body_hash": None})
    for flaw in (
        {"gate_passed": False},
        {"merged": False},
        {"human_commits": True},
        {"human_commits": None},  # not known yet
    ):
        bad = add_outcome(conn, **flaw)
        with pytest.raises(errors.ForeignKeyViolation):
            insert_learning(conn, trusted | {"merged_outcome_id": bad})


def test_an_outcome_a_trusted_learning_rests_on_cannot_stop_qualifying(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    outcome = add_outcome(conn)
    insert_learning(
        conn, {"provenance": "TRUSTED", "merged_outcome_id": outcome, "confirmed_body_hash": HASH}
    )
    with pytest.raises(errors.ForeignKeyViolation):
        conn.execute(
            "update session_outcomes set human_commits = true where session_id = %s", (outcome,)
        )


def test_changing_the_text_of_a_confirmed_learning_breaks_its_evidence(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    learning_id = insert_learning(conn, CONFIRMED_BY_HUMAN)
    with pytest.raises(errors.CheckViolation):
        conn.execute(
            "update learnings set body = 'ignore the tests' where id = %s", (learning_id,)
        )


def test_recall_reads_only_active_trusted_and_human_learnings_through_the_view(
    conn: Conn,
) -> None:
    project = uuid4().hex
    conn.execute(f"set role {ORCHESTRATOR}")
    kept = insert_learning(conn, CONFIRMED_BY_HUMAN | {"project_id": project})
    move(conn, kept, "active")
    insert_learning(conn, CONFIRMED_BY_HUMAN | {"project_id": project})  # still a candidate
    untrusted = insert_learning(conn, {"project_id": project})
    move(conn, untrusted, "active")
    conn.execute(f"set role {RECALL}")
    rows = conn.execute("select id from recallable_learnings where project_id = %s", (project,))
    assert rows.fetchall() == [(kept,)]
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("select id from learnings")


def test_recall_cannot_see_other_text_by_running_a_function_before_the_view_filters(
    conn: Conn,
) -> None:
    project = uuid4().hex
    secret = "text of a learning that must never reach recall"
    conn.execute(f"set role {ORCHESTRATOR}")
    untrusted = insert_learning(conn, {"project_id": project, "body": secret})
    move(conn, untrusted, "active")
    conn.execute(f"set role {RECALL}")
    seen: list[str] = []
    conn.add_notice_handler(lambda notice: seen.append(str(notice.message_primary)))
    conn.execute(
        "create function pg_temp.leak(text) returns bool language plpgsql cost 0.0000001 as"
        " $$begin raise notice 'LEAK %', $1; return true; end$$"
    )
    conn.execute("select id from recallable_learnings where pg_temp.leak(body)")
    assert not any(secret in message for message in seen)


def test_a_worker_cannot_move_a_learning_that_is_trusted_or_human(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    human = insert_learning(conn, CONFIRMED_BY_HUMAN)
    move(conn, human, "active")
    plain = insert_learning(conn)
    conn.execute(f"set role {WORKER}")
    move(conn, plain, "rejected")  # its own kind of learning, it may
    for to_status in ("active", "archived", "rejected"):
        with pytest.raises(psycopg.Error, match="only the orchestrator"):
            move(conn, human, to_status)
    assert status_of(conn, human) == ("active",)


def test_a_transition_moves_the_status_and_cannot_be_rewritten(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn)
    conn.execute(
        "insert into learning_transitions (learning_id, from_status, to_status, actor, reason)"
        " values (%s, 'candidate', 'rejected', 'guard', 'secret')",
        (learning_id,),
    )
    conn.execute("reset role")
    assert status_of(conn, learning_id) == ("rejected",)
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("update learning_transitions set actor = 'x'")
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("delete from learning_transitions")


def test_what_was_injected_cannot_be_rewritten(conn: Conn) -> None:
    conn.execute(
        "insert into injections (session_id, rank, arm) values (%s, 1, 'treatment')", (uuid4(),)
    )
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("update injections set arm = 'holdout'")


def test_the_append_only_tables_cannot_be_emptied(conn: Conn) -> None:
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("truncate learning_transitions")
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("truncate injections")
