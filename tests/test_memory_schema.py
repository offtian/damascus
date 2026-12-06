"""The memory schema holds the trust rule itself: what the database accepts, not what code asks."""

import hashlib
import shutil
import time
from collections.abc import Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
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

OLD = {"status": "active"}  # before the migration that defaults it, a row says its status
CONFIRMED_BY_HUMAN = {"provenance": "HUMAN", "confirmed_by": "ollie", "confirmed_body_hash": HASH}


@pytest.fixture(scope="module")
def url() -> Generator[str]:
    with cluster() as cluster_url:
        yield cluster_url


@pytest.fixture(scope="module")
def conn(url: str) -> Generator[Conn]:
    with psycopg.connect(url, autocommit=True) as connection:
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
        "insert into session_outcomes (session_id, ticket_id, spec_revision, success,"
        " gate_passed, merged, human_commits) values (%s, %s, 1, true, %s, %s, %s)",
        (session, uuid4(), values["gate_passed"], values["merged"], values["human_commits"]),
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


BLANKS = [
    "",
    " ",
    "\n",
    "\t",
    "\r\n",
    "\u00a0",
    "\u200b",
    "\u0085",  # next line
    "\u2028",  # line separator
    "\u3000",  # ideographic space
    "\u00ad",  # soft hyphen
    "\u3164",  # hangul filler
    "\u2800",  # braille blank
    "\ufe0f",  # variation selector
    "\u0301",  # a combining mark with nothing to combine with
    "\u0007",
    "\u007f",
    "\U000e0020",  # a tag space
    " \n\t\u00a0\u3000 ",
]
WORDS = ["a", "é", "日本", "😀", "x y", " x ", "\u0301e"]


def test_a_learning_has_text_and_a_confirmer_has_a_name(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    for blank in BLANKS:
        digest = hashlib.sha256(blank.encode()).hexdigest()
        with pytest.raises(errors.CheckViolation):
            insert_learning(conn, {"body": blank})
        with pytest.raises(errors.CheckViolation):
            insert_learning(
                conn, CONFIRMED_BY_HUMAN | {"body": blank, "confirmed_body_hash": digest}
            )
        with pytest.raises(errors.CheckViolation):
            insert_learning(conn, CONFIRMED_BY_HUMAN | {"confirmed_by": blank})


def test_what_counts_as_text_does_not_depend_on_the_database_locale(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute("create database c_locale template template0 locale 'C' encoding 'UTF8'")
    with psycopg.connect(url.replace("/postgres?", "/c_locale?"), autocommit=True) as c_locale:
        db.migrate(c_locale)
        for text, expected in [(blank, False) for blank in BLANKS] + [(w, True) for w in WORDS]:
            row = c_locale.execute("select has_text(%s)", (text,)).fetchone()
            assert row == (expected,), repr(text)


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


def test_a_worker_cannot_hide_a_learning_behind_a_temporary_table_of_the_same_name(
    conn: Conn,
) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    human = insert_learning(conn, CONFIRMED_BY_HUMAN)
    move(conn, human, "active")
    conn.execute(f"set role {WORKER}")
    conn.execute("create temp table learnings (id uuid, provenance text)")
    conn.execute("insert into learnings values (%s, 'UNTRUSTED')", (human,))
    with pytest.raises(psycopg.Error, match="only the orchestrator"):
        move(conn, human, "archived")
    conn.execute("drop table pg_temp.learnings")
    conn.execute("reset role")
    assert status_of(conn, human) == ("active",)


def test_a_transition_records_the_role_that_made_it_whatever_it_claims(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn)
    conn.execute(
        "insert into learning_transitions (learning_id, to_status, actor, db_role)"
        " values (%s, 'rejected', 'orchestrator', %s)",
        (learning_id, ORCHESTRATOR),
    )
    conn.execute("reset role")
    row = conn.execute(
        "select db_role from learning_transitions where learning_id = %s", (learning_id,)
    )
    assert row.fetchone() == (WORKER,)


def test_a_worker_cannot_slip_a_transition_in_while_the_orchestrator_raises_the_learning(
    url: str, conn: Conn
) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn)
    conn.execute("reset role")
    with psycopg.connect(url) as raiser, psycopg.connect(url, autocommit=True) as worker:
        raiser.execute(f"set role {ORCHESTRATOR}")
        raiser.execute(
            "update learnings set provenance = 'HUMAN', confirmed_by = 'ollie',"
            " confirmed_body_hash = %s where id = %s",
            (HASH, learning_id),
        )

        def worker_moves() -> str:
            worker.execute(f"set role {WORKER}")
            try:
                move(worker, learning_id, "archived")
            except psycopg.Error as error:
                return str(error)
            return "moved"

        with ThreadPoolExecutor(1) as pool:
            attempt = pool.submit(worker_moves)
            time.sleep(1)  # the worker is waiting on the row the raiser holds
            raiser.commit()
            assert "only the orchestrator" in attempt.result(timeout=10)
    assert status_of(conn, learning_id) == ("candidate",)


def test_raising_a_learning_sends_it_back_to_candidate(conn: Conn) -> None:
    conn.execute(f"set role {WORKER}")
    learning_id = insert_learning(conn)
    move(conn, learning_id, "active")  # a worker may activate its own, untrusted, learning
    conn.execute(f"set role {ORCHESTRATOR}")
    conn.execute(
        "update learnings set provenance = 'HUMAN', confirmed_by = 'ollie',"
        " confirmed_body_hash = %s where id = %s",
        (HASH, learning_id),
    )
    assert status_of(conn, learning_id) == ("candidate",)
    conn.execute(f"set role {RECALL}")
    rows = conn.execute("select id from recallable_learnings where id = %s", (learning_id,))
    assert rows.fetchall() == []


def test_a_change_of_class_is_logged_as_the_transition_it_makes(conn: Conn) -> None:
    conn.execute(f"set role {ORCHESTRATOR}")
    learning_id = insert_learning(conn, CONFIRMED_BY_HUMAN)
    move(conn, learning_id, "active")
    move(conn, learning_id, "archived")
    conn.execute("update learnings set provenance = 'UNTRUSTED' where id = %s", (learning_id,))
    assert status_of(conn, learning_id) == ("candidate",)
    conn.execute("reset role")
    log = conn.execute(
        "select to_status from learning_transitions where learning_id = %s order by at",
        (learning_id,),
    )
    assert [row[0] for row in log] == ["active", "archived", "candidate"]


def test_a_database_with_rows_from_the_looser_rules_upgrades(url: str, tmp_path: Path) -> None:
    """Rows the new rules would refuse go back to UNTRUSTED instead of stopping the migration."""
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute("create database upgrade")
    older = [path for path in sorted(db.MIGRATIONS.glob("*.sql")) if path.stem < "0006"]
    for path in older:
        shutil.copy(path, tmp_path)
    with psycopg.connect(url.replace("/postgres?", "/upgrade?"), autocommit=True) as conn:
        db.migrate(conn, tmp_path)
        session = uuid4()
        conn.execute(
            "insert into session_outcomes (session_id, success) values (%s, true)", (session,)
        )
        # Before this migration a row said its own status, and a TRUSTED one needed no flags.
        old = {"status": "active"}
        trusted = insert_learning(
            conn,
            old
            | {"provenance": "TRUSTED", "merged_outcome_id": session, "confirmed_body_hash": HASH},
        )
        unconfirmed = insert_learning(conn, old | CONFIRMED_BY_HUMAN | {"confirmed_by": ""})
        blank = insert_learning(conn, old | {"body": " "})
        kept = insert_learning(conn, old | CONFIRMED_BY_HUMAN)
        # Text the first version of the rule counted as text and the current one does not.
        hidden_name = insert_learning(conn, old | CONFIRMED_BY_HUMAN | {"confirmed_by": "\u00ad"})
        hidden_text = insert_learning(conn, old | {"body": "\u3164"})
        assert db.migrate(conn)[0] == "0006_memory_trust"
        everyone = [trusted, unconfirmed, blank, kept, hidden_name, hidden_text]
        rows = conn.execute(
            "select id, provenance, status from learnings where id = any(%s)", (everyone,)
        )
        assert {row[0]: row[1:] for row in rows} == {
            trusted: ("UNTRUSTED", "active"),
            unconfirmed: ("UNTRUSTED", "active"),
            blank: ("UNTRUSTED", "rejected"),
            kept: ("HUMAN", "active"),
            hidden_name: ("UNTRUSTED", "active"),
            hidden_text: ("UNTRUSTED", "rejected"),
        }
        # A row that had no text can be rewritten like any other, and its status has a transition.
        log = conn.execute(
            "select to_status from learning_transitions where learning_id = %s", (blank,)
        )
        assert log.fetchall() == [("rejected",)]
