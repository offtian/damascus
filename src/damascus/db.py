"""The Postgres connection and its schema.

Schema changes are numbered SQL files in `damascus/migrations`, applied in name order, each in
its own transaction, and recorded in `schema_migrations` so a file runs once. A file that fails
leaves nothing of itself behind. Migrations are only ever added; an applied file is not edited.
"""

from pathlib import Path

import psycopg

from damascus import settings

MIGRATIONS = Path(__file__).parent / "migrations"


def connect() -> psycopg.Connection[tuple[object, ...]]:
    """A connection to the database in `DAMASCUS_DATABASE_URL`; the caller closes it."""
    return psycopg.connect(settings.get().database_url)


def migrate(conn: psycopg.Connection[tuple[object, ...]], folder: Path = MIGRATIONS) -> list[str]:
    """Apply the migrations not yet recorded; the names applied, in order.

    The connection must have no transaction open: inside one, nothing here would commit, and the
    caller would think the schema was in place.
    """
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise RuntimeError("migrate needs a connection with no transaction open")
    # Every statement is inside a transaction block that commits, so the caller gets the
    # connection back with nothing open and can use `conn.transaction()` as a real transaction.
    with conn.transaction():
        conn.execute("create table if not exists schema_migrations (name text primary key)")
        applied = {row[0] for row in conn.execute("select name from schema_migrations")}
    done: list[str] = []
    for path in sorted(folder.glob("*.sql")):
        if path.stem in applied:
            continue
        with conn.transaction():
            conn.execute(path.read_bytes())
            conn.execute("insert into schema_migrations values (%s)", (path.stem,))
        done.append(path.stem)
    return done
