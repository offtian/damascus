"""Contracts between the orchestrator and a box.

A box receives a WorkPackage and returns a BoxResult; nothing else crosses the boundary.
Every model is frozen and rejects unknown fields. That does not inspect what text fields contain.
"""

from enum import StrEnum
from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from damascus.gate import TestOutcome, Verdict

NonEmpty = Annotated[str, StringConstraints(min_length=1)]
Count = Annotated[int, Field(ge=0)]
Positive = Annotated[int, Field(ge=1)]

MAX_BOX_MINUTES = 60


REPO_PATTERN = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"  # owner/name


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class Ticket(Frozen):
    ticket_id: UUID
    spec_revision: Positive
    repo: Annotated[str, StringConstraints(pattern=REPO_PATTERN)]
    base_commit: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    spec: NonEmpty
    acceptance_tests: tuple[NonEmpty, ...]  # pytest node ids
    file_scope: tuple[NonEmpty, ...]  # globs the patch may touch


class Budget(Frozen):
    max_turns: Positive
    max_tokens: Positive
    max_minutes: Annotated[int, Field(ge=1, le=MAX_BOX_MINUTES)]


class Provenance(StrEnum):
    """Only these two may enter a box; UNTRUSTED is unrepresentable here on purpose."""

    TRUSTED = "TRUSTED"
    HUMAN = "HUMAN"


class Learning(Frozen):
    learning_id: NonEmpty
    text: NonEmpty
    provenance: Provenance


class RecallPackage(Frozen):
    release_id: str | None = None
    learnings: tuple[Learning, ...] = ()


class SendBack(Frozen):
    """Why an earlier attempt at this ticket was sent back: closed enums, never prose."""

    review: Verdict
    gate_tests: TestOutcome


class WorkPackage(Frozen):
    ticket: Ticket
    budget: Budget
    recall: RecallPackage
    send_backs: tuple[SendBack, ...] = ()  # earlier attempts at this revision, oldest first


class BoxStatus(StrEnum):
    COMPLETED = "COMPLETED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    TIMED_OUT = "TIMED_OUT"
    ERROR = "ERROR"


class TestReport(Frozen):
    __test__: ClassVar[bool] = False  # not a pytest class

    passed: Count
    failed: Count
    errors: Count


class BoxResult(Frozen):
    ticket_id: UUID
    spec_revision: Positive
    status: BoxStatus
    patch: str  # unified diff, non-test files
    test_patch: str  # diff to tests, listed separately
    tests: TestReport
    turns_used: Count
    tokens_used: Count
