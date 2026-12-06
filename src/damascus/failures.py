"""Label a failed tool call by what went wrong, from its exit code and output alone.

The label is for the memory loop, which must not learn a workaround for a fault in the box. So
a box with no network is its own class, and a dependency that "cannot be found" because the
index was unreachable is that class and not a missing package. No model is involved: the same
output always gets the same label.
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


_NETWORK = _pattern(
    r"temporary failure in name resolution|name or service not known"
    r"|could not resolve host|nodename nor servname|\bdns error\b"
    r"|network is unreachable|no route to host|failed to establish a new connection"
    r"|max retries exceeded with url|\bgaierror\b|\bNameResolutionError\b"
    r"|\bConnectError\b|\[Errno 101\]|network was disabled|tcp connect error"
)
_TIMEOUT = _pattern(r"\bTimeout\b\s*>|\btimed out\b|\bTimeoutExpired\b|^Terminated$")

# Checked in order, after the network and the clock. Permission comes before a missing
# dependency because a denied path is not a package that was never installed.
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
        FailureClass.LINT_FAIL,
        _pattern(
            r"^\S+:\d+:\d+: [A-Z]{1,4}\d{2,4}\b|\bwould (?:be )?reformat|\(report[A-Z]\w+\)"
            r"|^\d+ errors?, \d+ warnings?|^Found \d+ errors?(?: in \d+ files?|\.)"
        ),
    ),
    (
        FailureClass.TEST_FAIL,
        _pattern(
            r"^(?:FAILED|ERROR) \S+|\b\d+ (?:failed|errors?)\b|\bAssertionError\b"
            r"|^E\s+assert\b|short test summary info|^E\s+\w+(?:Error|Exception)\b"
        ),
    ),
)

_TIMEOUT_EXIT_CODE = 124  # what `timeout(1)` exits with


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
    if _NETWORK.search(output):
        return FailureClass.NETWORK_BLOCKED
    if timed_out or exit_code == _TIMEOUT_EXIT_CODE or _TIMEOUT.search(output):
        return FailureClass.TIMEOUT
    for kind, pattern in _RULES:
        if pattern.search(output):
            return kind
    return FailureClass.OTHER
