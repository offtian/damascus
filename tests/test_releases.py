"""A memory release is a frozen set of learnings; recall reads one release and nothing else."""

import hashlib
from collections.abc import Generator
from uuid import UUID, uuid4

import psycopg
import pytest
from pg_env import cluster
from psycopg import errors

from damascus import db, releases

type Conn = psycopg.Connection[tuple[object, ...]]

BODY = "Run the full suite before submitting."
ORCHESTRATOR = "memory_orchestrator"
RECALL = "memory_recall"
WORKER = "memory_extractor"


@pytest.fixture(scope="module")
def conn() -> Generator[Conn]:
    with cluster() as url, psycopg.connect(url, autocommit=True) as connection:
        db.migrate(connection)
        yield connection


@pytest.fixture(autouse=True)
def fresh(conn: Conn) -> Generator[None]:
    """Each test starts with no release live or waiting to be rolled back to."""
    conn.execute("reset role")
    conn.execute("alter table memory_releases disable trigger user")
    conn.execute("update memory_releases set status = 'rolled_back' where status <> 'frozen'")
    conn.execute("alter table memory_releases enable trigger user")
    yield
    conn.execute("reset role")


def new_learning(conn: Conn, *, provenance: str = "HUMAN", body: str = BODY) -> UUID:
    """A learning as the orchestrator writes it, still a candidate."""
    learning_id = uuid4()
    confirmed = provenance == "HUMAN"
    conn.execute(f"set role {ORCHESTRATOR}")
    conn.execute(
        "insert into learnings (id, project_id, scope, kind, body, version, provenance,"
        " confirmed_by, confirmed_body_hash) values (%s, 'damascus', 'repo', 'lesson', %s, 1,"
        " %s, %s, %s)",
        (
            learning_id,
            body,
            provenance,
            "ollie" if confirmed else None,
            hashlib.sha256(body.encode()).hexdigest() if confirmed else None,
        ),
    )
    return learning_id


def active_learning(conn: Conn, *, provenance: str = "HUMAN", body: str = BODY) -> UUID:
    """A learning the orchestrator has confirmed and activated."""
    learning_id = new_learning(conn, provenance=provenance, body=body)
    move(conn, learning_id, "active")
    return learning_id


def move(conn: Conn, learning_id: UUID, to_status: str) -> None:
    conn.execute(
        "insert into learning_transitions (learning_id, to_status, actor) values (%s, %s, 'test')",
        (learning_id, to_status),
    )


def read_as_recall(conn: Conn, release_id: int) -> set[UUID]:
    conn.execute(f"set role {RECALL}")
    rows = conn.execute("select id from released_learnings where release_id = %s", (release_id,))
    found = {row[0] for row in rows.fetchall()}
    conn.execute("reset role")
    return {learning_id for learning_id in found if isinstance(learning_id, UUID)}


def frozen_with(conn: Conn, *learning_ids: UUID) -> int:
    conn.execute(f"set role {ORCHESTRATOR}")
    release_id = releases.freeze(conn)
    conn.execute("reset role")
    for learning_id in learning_ids:
        held = conn.execute(
            "select %s = any (learning_ids) from memory_releases where id = %s",
            (learning_id, release_id),
        )
        assert held.fetchone() == (True,)
    return release_id


def test_a_release_holds_the_learnings_recall_could_read_when_it_was_frozen(conn: Conn) -> None:
    kept = active_learning(conn)
    untrusted = active_learning(conn, provenance="UNTRUSTED")
    candidate = new_learning(conn)
    release_id = frozen_with(conn, kept)
    found = read_as_recall(conn, release_id)
    assert kept in found
    assert untrusted not in found
    assert candidate not in found


def test_recall_reads_the_release_it_is_pinned_to_not_what_became_active_later(
    conn: Conn,
) -> None:
    early = active_learning(conn)
    first = frozen_with(conn, early)
    later = active_learning(conn)
    second = frozen_with(conn, early, later)
    assert later not in read_as_recall(conn, first)
    assert {early, later} <= read_as_recall(conn, second)


def test_a_learning_withdrawn_after_the_freeze_leaves_the_release(conn: Conn) -> None:
    learning_id = active_learning(conn)
    release_id = frozen_with(conn, learning_id)
    assert learning_id in read_as_recall(conn, release_id)
    move(conn, learning_id, "rejected")
    assert learning_id not in read_as_recall(conn, release_id)


def test_a_learning_whose_class_changes_after_the_freeze_leaves_the_release(conn: Conn) -> None:
    learning_id = active_learning(conn)
    release_id = frozen_with(conn, learning_id)
    conn.execute(f"set role {ORCHESTRATOR}")
    conn.execute("update learnings set provenance = 'UNTRUSTED' where id = %s", (learning_id,))
    assert learning_id not in read_as_recall(conn, release_id)


def test_recall_can_read_nothing_but_a_release(conn: Conn) -> None:
    conn.execute(f"set role {RECALL}")
    for table in ("learnings", "recallable_learnings", "memory_releases"):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(f"select * from {table}")  # type: ignore[arg-type]
    assert conn.execute("select count(*) from released_learnings").fetchone() is not None
    assert conn.execute("select count(*) from live_release").fetchone() is not None


def test_recall_cannot_see_other_text_by_running_a_function_before_the_view_filters(
    conn: Conn,
) -> None:
    secret = "text of a learning outside the release"
    release_id = frozen_with(conn)
    active_learning(conn, provenance="UNTRUSTED", body=secret)
    conn.execute(f"set role {RECALL}")
    seen: list[str] = []
    conn.add_notice_handler(lambda notice: seen.append(str(notice.message_primary)))
    conn.execute(
        "create function pg_temp.leak(text) returns bool language plpgsql cost 0.0000001 as"
        " $$begin raise notice 'LEAK %', $1; return true; end$$"
    )
    conn.execute(
        "select id from released_learnings where release_id = %s and pg_temp.leak(body)",
        (release_id,),
    )
    assert not any(secret in message for message in seen)


def test_a_frozen_release_cannot_be_edited_or_removed(conn: Conn) -> None:
    release_id = frozen_with(conn, active_learning(conn))
    conn.execute(f"set role {ORCHESTRATOR}")
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("update memory_releases set learning_ids = '{}' where id = %s", (release_id,))
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("delete from memory_releases where id = %s", (release_id,))
    conn.execute("reset role")
    with pytest.raises(psycopg.Error, match="frozen"):
        conn.execute("update memory_releases set learning_ids = '{}' where id = %s", (release_id,))
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("delete from memory_releases where id = %s", (release_id,))
    with pytest.raises(psycopg.Error, match="append-only"):
        conn.execute("truncate memory_releases cascade")


def test_only_the_orchestrator_makes_or_moves_a_release(conn: Conn) -> None:
    release_id = frozen_with(conn)
    for role in (WORKER, RECALL):
        conn.execute(f"set role {role}")
        with pytest.raises(errors.InsufficientPrivilege):
            releases.freeze(conn)
        with pytest.raises(errors.InsufficientPrivilege):
            releases.promote(conn, release_id)
        conn.execute("reset role")
    assert releases.live(conn) is None


def test_promoting_makes_a_release_live_and_retires_the_one_before(conn: Conn) -> None:
    first, second = frozen_with(conn), frozen_with(conn)
    conn.execute(f"set role {ORCHESTRATOR}")
    releases.promote(conn, first)
    assert releases.live(conn) == first
    releases.promote(conn, second)
    assert releases.live(conn) == second
    states = conn.execute(
        "select id, status from memory_releases where id in (%s, %s) order by id", (first, second)
    )
    assert states.fetchall() == [(first, "retired"), (second, "live")]


def test_only_a_frozen_release_can_be_promoted_and_a_refusal_changes_nothing(conn: Conn) -> None:
    first, second = frozen_with(conn), frozen_with(conn)
    conn.execute(f"set role {ORCHESTRATOR}")
    releases.promote(conn, first)
    releases.promote(conn, second)
    with pytest.raises(LookupError):
        releases.promote(conn, first)  # retired, not frozen
    with pytest.raises(LookupError):
        releases.promote(conn, 10**9)
    assert releases.live(conn) == second


def test_the_database_allows_one_live_release_and_only_the_listed_moves(conn: Conn) -> None:
    first, second = frozen_with(conn), frozen_with(conn)
    conn.execute("update memory_releases set status = 'live' where id = %s", (first,))
    with pytest.raises(errors.UniqueViolation):
        conn.execute("update memory_releases set status = 'live' where id = %s", (second,))
    with pytest.raises(psycopg.Error, match="cannot go from"):
        conn.execute("update memory_releases set status = 'retired' where id = %s", (second,))
    conn.execute("update memory_releases set status = 'rolled_back' where id = %s", (first,))
    with pytest.raises(psycopg.Error, match="cannot go from"):
        conn.execute("update memory_releases set status = 'live' where id = %s", (first,))


def test_rolling_back_makes_the_release_before_live_again(conn: Conn) -> None:
    ids = [frozen_with(conn) for _ in range(3)]
    conn.execute(f"set role {ORCHESTRATOR}")
    for release_id in ids:
        releases.promote(conn, release_id)
    assert releases.rollback(conn) == ids[1]
    assert releases.live(conn) == ids[1]
    assert releases.rollback(conn) == ids[0]
    assert releases.rollback(conn) is None  # nothing is left to go back to
    assert releases.live(conn) is None
    with pytest.raises(LookupError):
        releases.rollback(conn)


def test_a_release_promoted_after_a_rollback_does_not_bring_back_the_one_rolled_back(
    conn: Conn,
) -> None:
    first, second, third = (frozen_with(conn) for _ in range(3))
    conn.execute(f"set role {ORCHESTRATOR}")
    releases.promote(conn, first)
    releases.promote(conn, second)
    assert releases.rollback(conn) == first
    releases.promote(conn, third)
    assert releases.rollback(conn) == first
    with pytest.raises(LookupError):
        releases.promote(conn, second)


def test_a_rollback_command_prints_the_release_that_is_live(
    conn: Conn, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = frozen_with(conn), frozen_with(conn)
    conn.execute(f"set role {ORCHESTRATOR}")
    releases.main(["promote", str(first)], conn)
    releases.main(["promote", str(second)], conn)
    releases.main(["rollback"], conn)
    assert capsys.readouterr().out.split() == [str(first), str(second), str(first)]
    assert releases.live(conn) == first


def test_the_learnings_of_a_release_come_back_as_values(conn: Conn) -> None:
    learning_id = active_learning(conn)
    release_id = frozen_with(conn, learning_id)
    conn.execute(f"set role {RECALL}")
    found = {learning.id: learning for learning in releases.learnings_in(conn, release_id)}
    assert found[learning_id].body == BODY
    assert releases.learnings_in(conn, 10**9) == []


def test_a_learning_whose_text_changes_after_the_freeze_leaves_the_release(conn: Conn) -> None:
    learning_id = active_learning(conn, body="evaluated text")
    release_id = frozen_with(conn, learning_id)
    new = "never evaluated text"
    conn.execute(f"set role {ORCHESTRATOR}")
    conn.execute(
        "update learnings set body = %s, confirmed_body_hash = %s where id = %s",
        (new, hashlib.sha256(new.encode()).hexdigest(), learning_id),
    )
    conn.execute("reset role")
    assert learning_id not in read_as_recall(conn, release_id)
    conn.execute(f"set role {RECALL}")
    bodies = conn.execute(
        "select body from released_learnings where release_id = %s", (release_id,)
    )
    texts = {row[0] for row in bodies.fetchall()}
    assert not texts & {"evaluated text", new}
    conn.execute("reset role")


def test_a_release_cannot_be_inserted_live_retired_or_with_other_text(conn: Conn) -> None:
    kept = active_learning(conn)
    conn.execute(f"set role {ORCHESTRATOR}")
    for statement in (
        "insert into memory_releases (learning_ids, learning_hashes, status)"
        " values ('{}', '{}', 'live')",
        "insert into memory_releases (learning_ids, learning_hashes, promoted_at)"
        " values ('{}', '{}', '2999-01-01')",
    ):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement)
    # Named ids with a hash that is not the learning's text, or ids that are not recallable.
    for ids, hashes in [([kept], ["0" * 64]), ([uuid4()], ["0" * 64])]:
        with pytest.raises(psycopg.Error, match="could read now"):
            conn.execute(
                "insert into memory_releases (learning_ids, learning_hashes) values (%s, %s)",
                (ids, hashes),
            )
    conn.execute("reset role")
    with pytest.raises(psycopg.Error, match="frozen"):  # not even the table's owner
        conn.execute(
            "insert into memory_releases (learning_ids, learning_hashes, status)"
            " values ('{}', '{}', 'live')"
        )


def test_rollback_cannot_be_steered_to_a_release_that_never_ran(conn: Conn) -> None:
    first, second = frozen_with(conn), frozen_with(conn)
    conn.execute(f"set role {ORCHESTRATOR}")
    releases.promote(conn, first)
    releases.promote(conn, second)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(
            "insert into memory_releases (learning_ids, learning_hashes, status, promoted_at)"
            " values ('{}', '{}', 'retired', '2999-01-01')"
        )
    assert releases.rollback(conn) == first
