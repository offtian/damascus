"""Store what happened to a ticket's work, joined to the session that did it.

An outcome row is the evidence the memory loop reads: whether the gate passed, how often the work
was sent back, whether it merged, and whether a human added commits first. The last is decided
by the commit the pull request was opened at, not by who authored the commits, because an author
can be written into a commit by anyone. The orchestrator records the head it opened; if the head
that merged is another commit, someone pushed after it, and the merge is not the agent's alone.
A merge with no recorded head is unknown, and unknown never earns trust.

The caller passes a connection that is already the orchestrator's role, which is the only role
that may write these rows.
"""

import re
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from damascus.pr import Api

type Conn = psycopg.Connection[tuple[object, ...]]

_COMMIT = re.compile(r"[0-9a-f]{40}")


def _once(conn: Conn, session_id: UUID, sql: LiteralString, *params: object) -> None:
    if conn.execute(sql, (*params, session_id)).rowcount != 1:
        raise LookupError(f"no outcome has been recorded for session {session_id}")


def record_gate(
    conn: Conn,
    session_id: UUID,
    *,
    ticket_id: UUID,
    spec_revision: int,
    gate_passed: bool,
    send_backs: int,
) -> None:
    """Start the outcome of a session; a second call for the same session changes nothing."""
    conn.execute(
        "insert into session_outcomes"
        " (session_id, ticket_id, spec_revision, gate_passed, send_backs)"
        " values (%s, %s, %s, %s, %s) on conflict (session_id) do nothing",
        (session_id, ticket_id, spec_revision, gate_passed, send_backs),
    )


def record_pr_opened(conn: Conn, session_id: UUID, head: str) -> None:
    """Remember the commit the pull request was opened at; the first one recorded stays."""
    _once(
        conn,
        session_id,
        "update session_outcomes set pr_head_sha = coalesce(pr_head_sha, %s)"
        " where session_id = %s",
        head,
    )


def record_merge(conn: Conn, session_id: UUID, *, merged_head: str) -> None:
    """Record a merge, and whether the head that merged is the one that was opened."""
    _once(
        conn,
        session_id,
        "update session_outcomes set merged = true, human_commits = (pr_head_sha <> %s),"
        " success = (pr_head_sha = %s) where session_id = %s",
        merged_head,
        merged_head,
    )


def record_correction(conn: Conn, session_id: UUID) -> None:
    """Count one correction the user made in the ticket's thread."""
    _once(
        conn,
        session_id,
        "update session_outcomes set user_corrections = coalesce(user_corrections, 0) + 1"
        " where session_id = %s",
    )


def pull_request_head(api: Api, token: str, repo: str, number: int) -> str:
    """The commit a pull request currently points at."""
    pull: Any = api("GET", f"/repos/{repo}/pulls/{number}", token, None)
    head = str(pull["head"]["sha"])
    if not _COMMIT.fullmatch(head):
        raise ValueError(f"GitHub returned {head!r} where a commit was expected")
    return head
