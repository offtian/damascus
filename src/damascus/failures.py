"""Label a failed tool call by what went wrong, from its exit code and output alone.

The label is for the memory loop, which must not learn a workaround for a fault in the box. So
a box with no network is its own class, and a package that "cannot be found" because the index
was unreachable is that class and not a missing package. No model is involved: the same output
always gets the same label.

It is written for the boxes, which have no network once they are built. A failed install or
download there is the network's fault whatever the package manager calls it.

Words in the output are not evidence by themselves: a test may assert on a message that says
"timed out", and a lint rule may name `ConnectError`. So the shape of the output decides first
(a lint report, a test that failed on an assertion) and the words only after that.
"""

import re
from enum import StrEnum


class FailureClass(StrEnum):
    TIMEOUT = "timeout"
    NETWORK_BLOCKED = "network_blocked"
    PERMISSION = "permission"
    MISSING_DEP = "missing_dep"
    LINT_FAIL = "lint_fail"
    TEST_FAIL = "test_fail"
    OTHER = "other"


def _pattern(text: str) -> re.Pattern[str]:
    return re.compile(text, re.IGNORECASE | re.MULTILINE)


# What a linter, formatter or type checker prints for a finding.
_LINT_REPORT = _pattern(
    r"^\S+:\d+:\d+: [A-Z]{1,4}\d{2,4}\b"  # concise: file:line:col: CODE message
    r"|^[A-Z]{1,4}\d{2,4} .*\n\s*--> \S+:\d+:\d+"  # ruff's default: CODE message, then the place
    r"|\bwould (?:be )?reformat|\(report[A-Z]\w+\)"
    r"|^\d+ errors?, \d+ warnings?|^Found \d+ errors?(?: in \d+ files?|\.)"
)

# A test run: pytest's summary lines, and the lines that give the reason a test failed.
_TEST_RUN = _pattern(r"^(?:FAILED|ERROR) \S+|\b\d+ (?:failed|errors?)\b|short test summary info")
_TEST_REASON = re.compile(
    r"^E\s+(?:[\w.]*\.)?(\w*(?:Error|Exception|Exit|Interrupt)|Failed|assert)\b", re.MULTILINE
)
_ASSERTION_REASONS = frozenset({"AssertionError", "assert", "Failed"})

_NETWORK = _pattern(
    r"temporary failure (?:in name resolution|resolving)|name or service not known"
    r"|could not resolve host|nodename nor servname|\bdns error\b|\bbad address\b"
    r"|network is unreachable|no route to host|failed to establish a new connection"
    r"|max retries exceeded with url|\bgaierror\b|\bNameResolutionError\b|\bConnectError\b"
    r"|\[Errno 101\]|network was disabled|tcp connect error|temporary error \(try again later\)"
    r"|\b(?:ENOTFOUND|EAI_AGAIN)\b|\bgetaddrinfo\b"
    # Package managers that cannot reach their index say the package does not exist.
    r"|no matching distribution found|could not find a version that satisfies"
    r"|unable to locate package|unable to select packages|^E: failed to fetch"
)
_TIMEOUT = _pattern(r"\bFailed: Timeout\s*>|\bTimeoutExpired\b|^Terminated$")

# Checked in order, after the shape of the output, the network and the clock. Permission comes
# before a missing dependency because a denied path is not a package that was never installed.
_RULES: tuple[tuple[FailureClass, re.Pattern[str]], ...] = (
    (
        FailureClass.PERMISSION,
        _pattern(
            r"permission denied|read-only file system|operation not permitted"
            r"|\bPermissionError\b|\[Errno (?:1|13|30)\]"
        ),
    ),
    (
        FailureClass.MISSING_DEP,
        _pattern(
            r"no module named|\bModuleNotFoundError\b|command not found|: not found$"
            r"|failed to spawn|^env: '[^']+': no such file or directory"
        ),
    ),
    (
        FailureClass.TEST_FAIL,
        _pattern(
            _TEST_RUN.pattern + r"|\bAssertionError\b|^E\s+assert\b|^E\s+\w+(?:Error|Exception)\b"
        ),
    ),
)

_TIMEOUT_EXIT_CODE = 124  # what `timeout(1)` exits with


def _failed_on_assertions(output: str) -> bool:
    """A test run in which every reason given for a failure is an assertion, not a fault."""
    if not _TEST_RUN.search(output) or _TIMEOUT.search(output):
        return False
    reasons = {match.group(1) for match in _TEST_REASON.finditer(output)}
    return bool(reasons) and reasons <= _ASSERTION_REASONS


def classify(
    output: str, exit_code: int | None, *, timed_out: bool = False
) -> FailureClass | None:
    """The class of a tool call that failed; `None` when it succeeded.

    A call that ran out of time has no exit code of its own, so the caller says so with
    `timed_out`. A call that was waiting on a blocked network is that network's fault, not
    slowness, so the network is checked before the clock.
    """
    if exit_code == 0 and not timed_out:
        return None
    if _LINT_REPORT.search(output):
        return FailureClass.LINT_FAIL
    if _failed_on_assertions(output):
        return FailureClass.TEST_FAIL
    if _NETWORK.search(output):
        return FailureClass.NETWORK_BLOCKED
    if timed_out or exit_code == _TIMEOUT_EXIT_CODE or _TIMEOUT.search(output):
        return FailureClass.TIMEOUT
    for kind, pattern in _RULES:
        if pattern.search(output):
            return kind
    return FailureClass.OTHER
