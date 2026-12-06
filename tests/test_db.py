from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from pg_env import cluster

from damascus import db


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with cluster() as url:
        yield url


def test_migrate_applies_each_file_once_in_name_order(postgres_url: str, tmp_path: Path) -> None:
    (tmp_path / "0002_b.sql").write_text("insert into t values ('b');")
    (tmp_path / "0001_a.sql").write_text("create table t (v text);")
    with psycopg.connect(postgres_url) as conn:
        conn.execute("drop table if exists t, schema_migrations")
        conn.commit()
        assert db.migrate(conn, tmp_path) == ["0001_a", "0002_b"]
        assert db.migrate(conn, tmp_path) == []
        assert conn.execute("select v from t").fetchall() == [("b",)]


def test_a_failing_file_leaves_nothing_applied(postgres_url: str, tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("create table u (v text); select * from missing;")
    with psycopg.connect(postgres_url) as conn:
        conn.execute("drop table if exists u, schema_migrations")
        conn.commit()
        with pytest.raises(psycopg.errors.UndefinedTable):
            db.migrate(conn, tmp_path)
        conn.rollback()
        assert conn.execute("select to_regclass('u')").fetchone() == (None,)
        conn.rollback()
        assert db.migrate(conn, tmp_path / "none") == []


def test_migrate_leaves_the_connection_with_no_open_transaction(postgres_url: str) -> None:
    with psycopg.connect(postgres_url) as conn:
        db.migrate(conn)
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_migrate_refuses_a_connection_that_already_has_a_transaction_open(
    postgres_url: str,
) -> None:
    """It could not commit its work there, and the caller would believe it had."""
    with psycopg.connect(postgres_url) as conn:
        conn.execute("select 1")
        with pytest.raises(RuntimeError, match="transaction"):
            db.migrate(conn)
