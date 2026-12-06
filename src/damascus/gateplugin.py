"""The pytest plugin the gate box loads: it reports each outcome to a file the gate reads.

The gate used to read pytest's printed output, which any code under test can add lines to. This
reports from inside pytest's own hooks instead, one JSON line per outcome: `["passed", id]` or
`["failed", id]`. The file is named by the `--gate-results` option.

Standard library only: it is loaded into the repository's own Python environment.
"""

import json
from pathlib import Path
from typing import Any, TextIO

_file: TextIO | None = None


def _write(outcome: str, nodeid: str) -> None:
    if _file is not None:
        _file.write(json.dumps([outcome, nodeid]) + "\n")
        _file.flush()


def pytest_addoption(parser: Any) -> None:
    parser.addoption("--gate-results", required=True)


def pytest_configure(config: Any) -> None:
    global _file
    _file = Path(config.getoption("--gate-results")).open("a", encoding="utf-8")  # noqa: SIM115


def pytest_runtest_logreport(report: Any) -> None:
    if report.failed:
        _write("failed", report.nodeid)
    elif report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
        _write("passed", report.nodeid)


def pytest_collectreport(report: Any) -> None:
    if report.failed:
        _write("failed", report.nodeid)
