"""What happens when the human writes in a spec thread or presses a button on its draft.

Each handler turns one Slack delivery into at most one thread event (`damascus.threads`) and
the side effects that follow. Only a user on the allowlist is heard: anyone else is logged and
ignored, whatever they send. Only the approve button creates a ticket, and only for the newest
draft: a button on an older one does nothing. A message while a ticket is building or in review
makes the spec a new revision, and the running ticket is cancelled, and its box gone, before
the next draft can be approved, so two tickets for one thread never run at once.

A correction (a message, or the revise button, once there is a draft to correct) is stored with
the ticket and revision it corrects, and never with its text. Ticket ids are derived from the
thread and revision, so a correction can name its ticket before the ticket exists and a retried
approval starts the same workflow.

The caller opens the Slack connection and starts the spec agent's box; these handlers do not.
"""

import json
import logging
from enum import StrEnum
from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg

from damascus.agents.spec import SpecDraft
from damascus.contracts import Budget, RecallPackage, Ticket, WorkPackage
from damascus.threads import Outcome, ThreadEvent, ThreadState, ThreadStore
from damascus.tickets import Builds

log = logging.getLogger(__name__)

type Conn = psycopg.Connection[tuple[object, ...]]


def ticket_repos(conn: Conn) -> list[str]:
    """The repositories with a ticket that has no merge or close recorded yet, which is where a
    pull request may still change; each once, in name order."""
    rows = conn.execute(
        "select distinct d.repo from thread_drafts d where d.repo is not null"
        " and not exists (select 1 from github_outcomes o where o.ticket_id = d.ticket_id"
        " and o.kind in ('MERGED', 'CLOSED')) order by d.repo"
    )
    return [str(row[0]) for row in rows]


def has_ticket_in(conn: Conn, repo: str) -> bool:
    """True if any ticket here was made for `repo`."""
    return (
        conn.execute("select 1 from thread_drafts where repo = %s limit 1", (repo,)).fetchone()
        is not None
    )


class Reply(StrEnum):
    IGNORED = "IGNORED"  # not on the allowlist, a repeat, or nothing to do in this state
    NOTED = "NOTED"  # a message while the spec agent is already drafting
    DRAFT = "DRAFT"  # the spec agent should write or rewrite the draft
    STALE = "STALE"  # a button on a draft that is not the newest
    BUILD_STARTED = "BUILD_STARTED"


class Button(StrEnum):
    APPROVE = "APPROVE"
    REVISE = "REVISE"


def ticket_id_for(channel: str, thread_ts: str, revision: int) -> UUID:
    """The id of the ticket that revision `revision` of this thread's spec becomes."""
    return uuid5(NAMESPACE_URL, f"damascus:{channel}/{thread_ts}/{revision}")


class Chat:
    def __init__(
        self,
        conn: Conn,
        builds: Builds,
        *,
        allowed: frozenset[str],
        repo: str,
        budget: Budget,
    ) -> None:
        self._conn, self._builds = conn, builds
        self._allowed, self._repo, self._budget = allowed, repo, budget
        self._threads = ThreadStore(conn)

    def _heard(self, user: str, channel: str, thread_ts: str) -> bool:
        if user in self._allowed:
            return True
        log.warning(
            "ignored a delivery from %s in %s/%s: not on the allowlist", user, channel, thread_ts
        )
        return False

    def has_thread(self, channel: str, thread_ts: str) -> bool:
        """Whether the thread was opened, by a mention the allowlist let through."""
        return self._threads.state(channel, thread_ts) is not None

    def latest_revision(self, channel: str, thread_ts: str) -> int:
        row = self._conn.execute(
            "select coalesce(max(revision), 0) from thread_drafts"
            " where channel = %s and thread_ts = %s",
            (channel, thread_ts),
        ).fetchone()
        return int(str(row[0])) if row else 0

    async def on_message(self, user: str, channel: str, thread_ts: str, event_id: str) -> Reply:
        """A message in the thread. The text itself goes to the spec agent, not through here."""
        if not self._heard(user, channel, thread_ts):
            return Reply.IGNORED
        state = self._threads.state(channel, thread_ts)
        if state is None:
            opened = self._threads.apply(channel, thread_ts, event_id, ThreadEvent.THREAD_OPENED)
            return Reply.DRAFT if opened.outcome is Outcome.APPLIED else Reply.IGNORED
        if state is ThreadState.DRAFTING:
            return Reply.NOTED
        if state in (ThreadState.DONE, ThreadState.ABANDONED):
            return Reply.IGNORED
        return await self._revise(user, channel, thread_ts, event_id, state, kind="CORRECTION")

    async def on_draft(
        self, channel: str, thread_ts: str, event_id: str, draft: SpecDraft, base_commit: str
    ) -> int:
        """Store the spec agent's draft as the thread's next revision and wait for approval.

        Returns the revision, which the approve and revise buttons carry. Raises if the thread
        is not being drafted. Called again with the same `event_id`, it returns the revision
        the first call stored.
        """
        with self._conn.transaction():
            result = self._threads.apply(channel, thread_ts, event_id, ThreadEvent.SPEC_DRAFTED)
            if result.outcome is Outcome.REJECTED:
                raise ValueError("the thread is not waiting for a draft")
            revision = self.latest_revision(channel, thread_ts)
            if result.outcome is Outcome.APPLIED:
                revision += 1
                self._conn.execute(
                    "insert into thread_drafts (channel, thread_ts, revision, ticket_id,"
                    " base_commit, spec, acceptance_tests, file_scope, repo)"
                    " values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)",
                    (
                        channel,
                        thread_ts,
                        revision,
                        ticket_id_for(channel, thread_ts, revision),
                        base_commit,
                        draft.spec,
                        json.dumps(draft.acceptance_tests),
                        json.dumps(draft.file_scope),
                        self._repo,
                    ),
                )
            return revision

    async def on_button(
        self,
        user: str,
        channel: str,
        thread_ts: str,
        event_id: str,
        button: Button,
        revision: int,
    ) -> Reply:
        """A press of approve or revise on the draft of `revision`."""
        if not self._heard(user, channel, thread_ts):
            return Reply.IGNORED
        if revision < 1 or revision != self.latest_revision(channel, thread_ts):
            return Reply.STALE
        match button:
            case Button.REVISE:
                # The approved draft's buttons stay on screen, so a press can come while its
                # ticket builds or its PR is open, and then the running ticket is cancelled.
                state = self._threads.state(channel, thread_ts)
                if state is None or state not in (
                    ThreadState.AWAITING_APPROVAL,
                    ThreadState.BUILDING,
                    ThreadState.IN_REVIEW,
                ):
                    return Reply.IGNORED
                return await self._revise(
                    user, channel, thread_ts, event_id, state, kind="REVISION"
                )
            case Button.APPROVE:
                return await self._approve(channel, thread_ts, event_id, revision)

    async def _revise(
        self,
        user: str,
        channel: str,
        thread_ts: str,
        event_id: str,
        state: ThreadState,
        *,
        kind: str,
    ) -> Reply:
        revision = self.latest_revision(channel, thread_ts)
        ticket_id = ticket_id_for(channel, thread_ts, revision)
        with self._conn.transaction():
            result = self._threads.apply(channel, thread_ts, event_id, ThreadEvent.SPEC_REVISED)
            if result.outcome is not Outcome.APPLIED:
                return Reply.IGNORED
            self._conn.execute(
                "insert into human_signals (channel, thread_ts, signal_id, kind, user_id,"
                " ticket_id, spec_revision, thread_state) values (%s, %s, %s, %s, %s, %s, %s, %s)"
                " on conflict do nothing",
                (channel, thread_ts, event_id, kind, user, ticket_id, revision, state.value),
            )
        if state in (ThreadState.BUILDING, ThreadState.IN_REVIEW):
            await self._builds.cancel(ticket_id, revision)
        return Reply.DRAFT

    async def _approve(self, channel: str, thread_ts: str, event_id: str, revision: int) -> Reply:
        result = self._threads.apply(channel, thread_ts, event_id, ThreadEvent.APPROVED)
        if result.outcome is Outcome.REJECTED or result.state is not ThreadState.BUILDING:
            return Reply.IGNORED
        # An earlier revision's workflow is stopped before this one starts, also when the
        # message that should have stopped it was lost; stopping one that is not running does
        # nothing.
        for earlier in range(1, revision):
            await self._builds.cancel(ticket_id_for(channel, thread_ts, earlier), earlier)
        await self._builds.start(self._package(channel, thread_ts, revision))
        return Reply.BUILD_STARTED

    def _package(self, channel: str, thread_ts: str, revision: int) -> WorkPackage:
        row = self._conn.execute(
            "select ticket_id, base_commit, spec, acceptance_tests, file_scope from thread_drafts"
            " where channel = %s and thread_ts = %s and revision = %s",
            (channel, thread_ts, revision),
        ).fetchone()
        if row is None:
            raise LookupError(f"no draft {revision} in {channel}/{thread_ts}")
        ticket_id, base_commit, spec, tests, scope = row
        assert isinstance(tests, list) and isinstance(scope, list)
        tests, scope = cast(list[object], tests), cast(list[object], scope)
        return WorkPackage(
            ticket=Ticket(
                ticket_id=UUID(str(ticket_id)),
                spec_revision=revision,
                repo=self._repo,
                base_commit=str(base_commit),
                spec=str(spec),
                acceptance_tests=tuple(str(t) for t in tests),
                file_scope=tuple(str(g) for g in scope),
            ),
            budget=self._budget,
            recall=RecallPackage(),
        )
