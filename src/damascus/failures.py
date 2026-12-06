"""Label a failed tool call by what went wrong, from its exit code and output alone.

The label is for the memory loop, which must not learn a workaround for a fault in the box. So
a box with no network is its own class, and a package that "cannot be found" because the index
was unreachable is that class and not a missing package. No model is involved: the same output
always gets the same label.

It is written for the boxes, which have no network once they are built. A failed install or
download there is the network's fault whatever the package manager calls it.

Words in the output are not evidence by themselves: a test may assert on a message that says
"timed out", a test id may contain "no route to host", and a lint rule may name `ConnectError`.
So the shape of the output decides first. A lint report is lint_fail. In a test run only the
lines that name an exception can show a fault, and when none of them names anything but an
assertion the run is test_fail. Anything else is read by its words.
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
    r"|^\S+:\d+: \[[A-Z]{1,4}\d{2,4}\]"  # pylint format
    r'|"code":\s*"[A-Z]{1,4}\d{2,4}"'  # json format
    r"|^[A-Z]{1,4}\d{2,4} .*\n\s*--> \S+:\d+:\d+"  # ruff's default: CODE message, then the place
    r"|^\S+:\d+(?::\d+)?: error: .*\[[\w-]+\]$"  # mypy, with or without its summary
    r"|\bwould (?:be )?reformat|\(report[A-Z]\w+\)"
    r"|^\d+ errors?, \d+ warnings?|^Found \d+ errors?(?: in \d+ files?|\.)"
)

# A test run: pytest's summary lines and unittest's.
_TEST_RUN = _pattern(
    r"^(?:FAILED|ERROR) \S+|\b\d+ (?:failed|errors?)\b|short test summary info"
    r"|^FAILED \((?:failures|errors)=\d+|^(?:FAIL|ERROR): \S+ \("
)

# The lines of a test run that give a reason for a failure: pytest's `E` lines and summary lines
# and a traceback's last line. `kind` is the exception's name.
_REASON = re.compile(
    r"^(?:E\s+|(?:FAILED|ERROR) \S+ - )(?P<kind>(?:\w+\.)*\w+):(?:\s.*)?$"
    r"|^(?P<bare>(?:\w+\.)*\w*(?:Error|Exception|Exit|Interrupt|Failed)):(?:\s.*)?$",
    re.MULTILINE,
)
_ASSERTION_KINDS = frozenset({"AssertionError", "Failed"})  # pytest's `Failed` is `pytest.fail`

_NETWORK = _pattern(
    r"temporary failure (?:in name resolution|resolving)|name or service not known"
    r"|could not resolve host|nodename nor servname|\bdns error\b|\bbad address\b"
    r"|network (?:is )?unreachable|no route to host|failed to establish a new connection"
    r"|max retries exceeded with url|\bgaierror\b|\bNameResolutionError\b|\bConnectError\b"
    r"|\[Errno 101\]|network was disabled|tcp connect error|temporary error \(try again later\)"
    r"|\b(?:ENOTFOUND|EAI_AGAIN)\b|\bgetaddrinfo\b"
    # Package managers that cannot reach their index say the package does not exist.
    r"|no matching distribution found|could not find a version that satisfies"
    r"|unable to locate package|unable to select packages|^E: failed to fetch"
)
# pytest-timeout's own words, in either of its methods, and what `timeout(1)` and subprocess say.
_TIMEOUT = _pattern(r"\bFailed: Timeout\b|^\+{5,} Timeout \+{5,}$|\bTimeoutExpired\b|^Terminated$")
_PERMISSION = _pattern(
    r"permission denied|read-only file system|operation not permitted|\bPermissionError\b"
    r"|\[Errno (?:1|13|30)\]|no usable temporary directory"
)
_MISSING_DEP = _pattern(
    r"no module named|\bModuleNotFoundError\b|command not found|: not found$"
    r"|failed to spawn|^env: '[^']+': no such file or directory"
)
_ASSERTED = _pattern(r"\bAssertionError\b|^E\s+assert\b")

_TIMEOUT_EXIT_CODE = 124  # what `timeout(1)` exits with


def _fault_lines(output: str) -> str:
    """The reason lines of a test run that name something other than a failed assertion."""
    faults = [
        line.group(0)
        for line in _REASON.finditer(output)
        if (line["kind"] or line["bare"]).rsplit(".", 1)[-1] not in _ASSERTION_KINDS
        or _TIMEOUT.search(line.group(0))
    ]
    faults += [
        line.group(0) for line in _TIMEOUT.finditer(output) if line.group(0).startswith("+")
    ]
    return "\n".join(faults)


def _by_words(text: str, exit_code: int | None, timed_out: bool) -> FailureClass | None:
    """The class the words in `text` point to. A call that was waiting on a blocked network is
    that network's fault, not slowness, so the network is checked before the clock."""
    if _NETWORK.search(text):
        return FailureClass.NETWORK_BLOCKED
    if timed_out or exit_code == _TIMEOUT_EXIT_CODE or _TIMEOUT.search(text):
        return FailureClass.TIMEOUT
    if _PERMISSION.search(text):
        return FailureClass.PERMISSION
    if _MISSING_DEP.search(text):
        return FailureClass.MISSING_DEP
    return None


def classify(
    output: str, exit_code: int | None, *, timed_out: bool = False
) -> FailureClass | None:
    """The class of a tool call that failed; `None` when it succeeded.

    A call that ran out of time has no exit code of its own, so the caller says so with
    `timed_out`.
    """
    if exit_code == 0 and not timed_out:
        return None
    if _LINT_REPORT.search(output):
        return FailureClass.LINT_FAIL
    if _TEST_RUN.search(output):
        return _by_words(_fault_lines(output), exit_code, timed_out) or FailureClass.TEST_FAIL
    found = _by_words(output, exit_code, timed_out)
    if found:
        return found
    return FailureClass.TEST_FAIL if _ASSERTED.search(output) else FailureClass.OTHER
