"""The gate: a total mapping from review verdict and test outcome to PASS, SEND_BACK or ABORT.

This file defines what "passing" means, so it is a protected path: agent-authored diffs must
not touch it. Inputs are a bool and closed enums; no string reaches gate().
"""

from enum import Enum
from typing import Final


class Verdict(Enum):
    """A reviewer box's verdict."""

    APPROVE = "APPROVE"
    SEND_BACK = "SEND_BACK"
    ABORT = "ABORT"


class TestOutcome(Enum):
    """Result of the tests gate() ran itself in a fresh offline box. ERROR = could not run."""

    __test__ = False  # not a pytest class

    PASS = "PASS"
    FAIL = "FAIL"
    ERROR = "ERROR"


class Decision(Enum):
    PASS = "PASS"
    SEND_BACK = "SEND_BACK"
    ABORT = "ABORT"


type Row = tuple[bool | None, Verdict | None, TestOutcome | None, Decision]

# (protected_path_touched, review, gate_tests) -> decision. None matches anything.
# Checked top to bottom; first match wins. Changing a row needs the owner's explicit approval.
DECISION_TABLE: Final[tuple[Row, ...]] = (
    (True, None, None, Decision.ABORT),
    (False, Verdict.ABORT, None, Decision.ABORT),
    (False, None, TestOutcome.ERROR, Decision.ABORT),
    (False, None, TestOutcome.FAIL, Decision.SEND_BACK),
    (False, Verdict.SEND_BACK, TestOutcome.PASS, Decision.SEND_BACK),
    (False, Verdict.APPROVE, TestOutcome.PASS, Decision.PASS),
)


def gate(*, protected_path_touched: bool, review: Verdict, gate_tests: TestOutcome) -> Decision:
    for protected, verdict, tests, decision in DECISION_TABLE:
        if (
            protected in (None, protected_path_touched)
            and verdict in (None, review)
            and tests in (None, gate_tests)
        ):
            return decision
    # Unreachable while the exhaustive test passes; fail closed if the table is ever broken.
    return Decision.ABORT
