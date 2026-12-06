"""Memory releases: freeze a set of learnings, make one live, roll back to the one before.

A release is a list of learning ids and text hashes taken from what recall could read at that
moment. It never changes after that. Recall reads one release by id, the live one or one an
evaluation arm is pinned to, and sees a release's learnings only while each is still active and
TRUSTED or HUMAN and its text is the one frozen, so withdrawing or editing a learning removes it
from every release that held it.

Whether a release deserves to go live is decided elsewhere, by the paired evaluation; `promote`
only moves it. The caller passes a connection that is already the orchestrator's role, which is
the only role that may freeze or move a release; `learnings_in` is the one call that runs as
the recall role.
"""

import sys
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict

type Conn = psycopg.Connection[tuple[object, ...]]


class ReleasedLearning(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    project_id: str
    scope: str
    kind: str
    body: str
    version: int
    provenance: str


def freeze(conn: Conn) -> int:
    """Freeze what recall can read now as a new release, and return its id.

    The release holds each learning's id and the hash of its text; edit the text later and the
    learning leaves the release, it does not change in it."""
    row = conn.execute(
        "insert into memory_releases (learning_ids, learning_hashes)"
        " select coalesce(array_agg(id order by id), '{}'),"
        " coalesce(array_agg(encode(sha256(convert_to(body, 'UTF8')), 'hex') order by id), '{}')"
        " from recallable_learnings returning id"
    ).fetchone()
    assert row is not None
    return int(str(row[0]))


def live(conn: Conn) -> int | None:
    """The id of the release that is live, if any."""
    row = conn.execute("select id from live_release").fetchone()
    return None if row is None else int(str(row[0]))


def promote(conn: Conn, release_id: int) -> None:
    """Make a frozen release the live one; the release that was live is retired.

    Raises `LookupError`, and changes nothing, if the release is not frozen.
    """
    with conn.transaction():
        conn.execute("update memory_releases set status = 'retired' where status = 'live'")
        moved = conn.execute(
            "update memory_releases set status = 'live' where id = %s and status = 'frozen'",
            (release_id,),
        )
        if moved.rowcount != 1:
            raise LookupError(f"release {release_id} is not frozen")


def rollback(conn: Conn) -> int | None:
    """Retire the live release for good and make the one promoted before it live again.

    Returns the id now live, or None when no earlier release is left, in which case recall has
    nothing to read. Raises `LookupError` when no release is live.
    """
    with conn.transaction():
        moved = conn.execute(
            "update memory_releases set status = 'rolled_back' where status = 'live'"
        )
        if moved.rowcount != 1:
            raise LookupError("no release is live")
        row = conn.execute(
            "update memory_releases set status = 'live' where id = ("
            " select id from memory_releases where status = 'retired'"
            " order by promoted_at desc, id desc limit 1) returning id"
        ).fetchone()
    return None if row is None else int(str(row[0]))


def learnings_in(conn: Conn, release_id: int) -> list[ReleasedLearning]:
    """What recall may read from one release, as the recall role."""
    rows = conn.execute(
        "select id, project_id, scope, kind, body, version, provenance from released_learnings"
        " where release_id = %s order by id",
        (release_id,),
    )
    return [
        ReleasedLearning(
            id=UUID(str(r[0])),
            project_id=str(r[1]),
            scope=str(r[2]),
            kind=str(r[3]),
            body=str(r[4]),
            version=int(str(r[5])),
            provenance=str(r[6]),
        )
        for r in rows
    ]


def main(argv: list[str], conn: Conn) -> None:
    """`freeze`, `promote ID` or `rollback`, printing the id of the release concerned."""
    match argv:
        case ["freeze"]:
            print(freeze(conn))
        case ["promote", release_id]:
            promote(conn, int(release_id))
            print(release_id)
        case ["rollback"]:
            print(rollback(conn))
        case _:
            raise SystemExit("usage: python -m damascus.releases freeze | promote ID | rollback")


if __name__ == "__main__":
    from damascus import db

    with db.connect() as connection:
        connection.execute("set role memory_orchestrator")
        main(sys.argv[1:], connection)
