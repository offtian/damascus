"""What GitHub says happened to the pull requests the factory opened.

A webhook delivery goes through `verify_signature` and then `GitHubEvents.handle`; `reconcile`
asks the API for the same facts and stores any that no delivery brought. Both end in the same
idempotent writer, so a delivery that arrives twice, or after reconcile found its fact, adds
nothing. The facts are PR opened, review approved, changes requested or commented, merged, closed
without a merge, and reverted within 14 days of the merge.

Only a pull request on a branch the factory named (`ticket-<id>-r<n>`) for a ticket a thread
produced for this repository is ours; every other delivery is ignored. A merge also moves the
thread to DONE, a close without a merge to ABANDONED, records the merge on the ticket's outcome
row (see `outcomes`) and tells the ticket's workflow, which is waiting for it. No review text is
stored.

Webhooks need an address GitHub can reach, which a Mac behind a router does not have; without one,
`reconcile` run often enough does the same work by polling.
"""

import hashlib
import hmac
import re
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from damascus import outcomes
from damascus.pr import Api
from damascus.threads import ThreadEvent, ThreadStore
from damascus.tickets import Builds

type Conn = psycopg.Connection[tuple[object, ...]]

REVERT_WINDOW = timedelta(days=14)
_BRANCH = re.compile(
    r"ticket-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-r(\d+)"
)
_REVERTS = re.compile(r"\bReverts\s+([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)")
_REVIEWS = {
    "APPROVED": "REVIEW_APPROVED",
    "CHANGES_REQUESTED": "REVIEW_CHANGES_REQUESTED",
    "COMMENTED": "REVIEW_COMMENTED",
}


def verify_signature(secret: bytes, body: bytes, header: str | None) -> bool:
    """True if `header` (X-Hub-Signature-256) is the HMAC-SHA256 of the raw body under `secret`.

    Check this before parsing the body: only a delivery that passes is a message from GitHub.
    """
    if not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode())


def _time(value: Any) -> datetime:
    return datetime.fromisoformat(str(value)).astimezone(UTC)


class GitHubEvents:
    def __init__(self, conn: Conn, builds: Builds, *, repo: str) -> None:
        self._conn, self._builds, self._repo = conn, builds, repo

    async def handle(self, event: str, payload: dict[str, Any]) -> int:
        """Store what one delivery says; the number of outcomes that were new."""
        repository = payload.get("repository")
        if not isinstance(repository, dict) or repository.get("full_name") != self._repo:  # pyright: ignore[reportUnknownMemberType]
            return 0
        raw: Any = payload.get("pull_request")
        if not isinstance(raw, dict):
            return 0
        pull = cast(dict[str, Any], raw)
        match event, payload.get("action"):
            case "pull_request", "opened":
                return await self._pull(pull, opened_only=True)
            case "pull_request", "closed":
                return await self._pull(pull)
            case "pull_request_review", "submitted":
                return self._review(pull, payload.get("review"))
            case _:
                return 0

    async def reconcile(self, api: Api, token: str) -> int:
        """Read every pull request and its reviews from the API and store what is missing;
        the number of outcomes that were missing. A run that returns 0 found nothing to add."""
        added, page = 0, 1
        while True:
            pulls: Any = api(
                "GET", f"/repos/{self._repo}/pulls?state=all&per_page=100&page={page}", token, None
            )
            for pull in pulls:
                added += await self._pull(pull)
                if self._ticket(pull) is not None:
                    reviews: Any = api(
                        "GET", f"/repos/{self._repo}/pulls/{pull['number']}/reviews", token, None
                    )
                    added += sum(self._review(pull, review) for review in reviews)
            if len(pulls) < 100:
                return added
            page += 1

    # -- one pull request

    def _ticket(self, pull: dict[str, Any]) -> tuple[UUID, int] | None:
        found = _BRANCH.fullmatch(str(pull.get("head", {}).get("ref", "")))
        if found is None:
            return None
        ticket_id = UUID(found.group(1))
        known = self._conn.execute(
            "select 1 from thread_drafts where ticket_id = %s and repo = %s",
            (ticket_id, self._repo),
        ).fetchone()
        return (ticket_id, int(found.group(2))) if known else None

    async def _pull(self, pull: dict[str, Any], *, opened_only: bool = False) -> int:
        added = self._revert(pull)
        ours = self._ticket(pull)
        if ours is None:
            return added
        ticket_id, revision = ours
        number, head = int(pull["number"]), str(pull["head"]["sha"])
        # Only the delivery that opened the pull request knows the commit it was opened at; from
        # any later fact the head may already include a human's commits, so it is left unknown.
        first = head if opened_only else None
        added += self._store(
            number, "opened", "OPENED", ticket_id, first, _time(pull["created_at"])
        )
        if first is not None:
            self._session_pr_opened(ticket_id, revision, first)
        if opened_only or pull.get("state") != "closed":
            return added
        if pull.get("merged_at"):
            new = self._store(
                number, "merged", "MERGED", ticket_id, head, _time(pull["merged_at"])
            )
            self._thread_event(ticket_id, ThreadEvent.PR_MERGED)
            self._session_merged(ticket_id, revision, head)
            await self._builds.merged(ticket_id, revision, str(pull["html_url"]))
        else:
            when = _time(pull.get("closed_at") or pull["created_at"])
            new = self._store(number, "closed", "CLOSED", ticket_id, head, when)
            self._thread_event(ticket_id, ThreadEvent.PR_CLOSED)
        return added + new

    def _review(self, pull: dict[str, Any], review: Any) -> int:
        ours = self._ticket(pull)
        if ours is None or not isinstance(review, dict):
            return 0
        kind = _REVIEWS.get(str(review.get("state", "")).upper())  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        if kind is None:
            return 0  # a dismissed or pending review says nothing yet
        when = _time(review.get("submitted_at") or pull["updated_at"])  # pyright: ignore[reportUnknownMemberType]
        return self._store(
            int(pull["number"]), f"review:{review['id']}", kind, ours[0], None, when
        )

    def _revert(self, pull: dict[str, Any]) -> int:
        """A pull request that says `Reverts owner/repo#N` reverts N if N merged in the last 14
        days before this one was opened."""
        found = _REVERTS.search(str(pull.get("body") or ""))
        if found is None or found.group(1) != self._repo:
            return 0
        reverted = int(found.group(2))
        row = self._conn.execute(
            "select ticket_id, happened_at from github_outcomes"
            " where repo = %s and pr_number = %s and key = 'merged'",
            (self._repo, reverted),
        ).fetchone()
        if row is None:
            return 0
        opened = _time(pull["created_at"])
        merged = row[1]
        assert isinstance(merged, datetime)
        if not timedelta(0) <= opened - merged <= REVERT_WINDOW:
            return 0
        return self._store(
            reverted, f"reverted-by:{pull['number']}", "REVERTED", UUID(str(row[0])), None, opened
        )

    # -- the writes

    def _store(
        self,
        number: int,
        key: str,
        kind: str,
        ticket_id: UUID,
        head: str | None,
        when: datetime,
    ) -> int:
        return self._conn.execute(
            "insert into github_outcomes (repo, pr_number, key, kind, ticket_id, head_sha,"
            " happened_at) values (%s, %s, %s, %s, %s, %s, %s) on conflict do nothing",
            (self._repo, number, key, kind, ticket_id, head, when),
        ).rowcount

    def _thread_event(self, ticket_id: UUID, event: ThreadEvent) -> None:
        row = self._conn.execute(
            "select channel, thread_ts from thread_drafts where ticket_id = %s", (ticket_id,)
        ).fetchone()
        assert row is not None
        ThreadStore(self._conn).apply(
            str(row[0]), str(row[1]), f"{ticket_id}:{event.value}", event
        )

    def _session(self, ticket_id: UUID, revision: int) -> UUID | None:
        """The session whose patch passed the gate for this ticket revision, if exactly one."""
        rows = self._conn.execute(
            "select session_id from session_outcomes"
            " where ticket_id = %s and spec_revision = %s and gate_passed",
            (ticket_id, revision),
        ).fetchall()
        return UUID(str(rows[0][0])) if len(rows) == 1 else None

    def _session_pr_opened(self, ticket_id: UUID, revision: int, head: str) -> None:
        if (session := self._session(ticket_id, revision)) is not None:
            outcomes.record_pr_opened(self._conn, session, head)

    def _session_merged(self, ticket_id: UUID, revision: int, head: str) -> None:
        if (session := self._session(ticket_id, revision)) is not None:
            outcomes.record_merge(self._conn, session, merged_head=head)
