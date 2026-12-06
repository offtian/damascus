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
    """Insert one learning as the current role and return its id."""
    learning_id = uuid4()
    row: dict[str, object] = {
        "id": learning_id,
        "project_id": "damascus",
        "scope": "repo",
        "kind": "lesson",
        "body": BODY,
        "status": "active",
        "version": 1,
        **(extra or {}),
    }
    query = sql.SQL("insert into learnings ({}) values ({})").format(
        sql.SQL(", ").join(map(sql.Identifier, row)),
        sql.SQL(", ").join(sql.Placeholder() * len(row)),
    )
    conn.execute(query, list(row.values()))
    return learning_id


def test_migrating_again_applies_nothing(conn: Conn) -> None:
    assert db.migrate(conn) == []


def test_a_learning_the_extractor_writes_is_untrusted(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn)
    conn.execute("reset role")
    row = conn.execute("select provenance from learnings where id = %s", (learning_id,))
    assert row.fetchone() == ("UNTRUSTED",)


def test_the_extractor_cannot_write_the_class_or_its_evidence(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    evidence: dict[str, object] = {
        "provenance": "TRUSTED",
        "merged_outcome_id": uuid4(),
        "confirmed_by": "ollie",
        "confirmed_body_hash": HASH,
    }
    for column, value in evidence.items():
        with pytest.raises(errors.InsufficientPrivilege):
            insert_learning(conn, {column: value})
    learning_id = insert_learning(conn)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update learnings set provenance = 'TRUSTED' where id = %s", (learning_id,))
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update learnings set body = 'other' where id = %s", (learning_id,))


def test_a_human_confirmed_learning_needs_the_confirmer_and_the_exact_text(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    insert_learning(conn, CONFIRMED_BY_HUMAN)
    with pytest.raises(errors.CheckViolation):  # no confirmer
        insert_learning(conn, CONFIRMED_BY_HUMAN | {"confirmed_by": None})
    with pytest.raises(errors.CheckViolation):  # the human confirmed other text
        insert_learning(conn, CONFIRMED_BY_HUMAN | {"confirmed_body_hash": WRONG_HASH})


def test_a_trusted_learning_needs_a_merged_outcome_and_the_exact_text(conn: Conn) -> None:
    session = uuid4()
    conn.execute(f"set role {ORCHESTRATOR}")
    conn.execute(
        "insert into session_outcomes (session_id, success) values (%s, true)", (session,)
    )
    trusted = {"provenance": "TRUSTED", "merged_outcome_id": session, "confirmed_body_hash": HASH}
    insert_learning(conn, trusted)
    with pytest.raises(errors.CheckViolation):  # no outcome
        insert_learning(conn, trusted | {"merged_outcome_id": None})
    with pytest.raises(errors.ForeignKeyViolation):  # an outcome that does not exist
        insert_learning(conn, trusted | {"merged_outcome_id": uuid4()})
    with pytest.raises(errors.CheckViolation):  # text that was not the text approved
        insert_learning(conn, trusted | {"confirmed_body_hash": WRONG_HASH})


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
    conn.execute("delete from learnings")
    conn.execute(f"set role {ORCHESTRATOR}")
    kept = insert_learning(conn, CONFIRMED_BY_HUMAN)
    insert_learning(conn, CONFIRMED_BY_HUMAN | {"status": "candidate"})
    insert_learning(conn)  # active but untrusted
    conn.execute(f"set role {RECALL}")
    assert conn.execute("select id from recallable_learnings").fetchall() == [(kept,)]
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("select id from learnings")


def test_a_transition_moves_the_status_and_cannot_be_rewritten(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn, {"status": "candidate"})
    conn.execute(
        "insert into learning_transitions (learning_id, from_status, to_status, actor, reason)"
        " values (%s, 'candidate', 'rejected', 'guard', 'secret')",
        (learning_id,),
    )
    conn.execute("reset role")
    row = conn.execute("select status from learnings where id = %s", (learning_id,))
    assert row.fetchone() == ("rejected",)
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
