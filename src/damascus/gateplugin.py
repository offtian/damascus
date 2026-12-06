"""The pytest plugin the gate box loads: it reports each outcome to a file the gate reads.

The gate used to read pytest's printed output, which any code under test can add lines to. This
reports from inside pytest's own hooks instead, one JSON line per outcome: `["passed", id]` or
`["failed", id]`. The file is named by the `--gate-results` option.

Standard library only: it is loaded into the repository's own Python environment.

Run as a script, it is also the launcher that starts pytest, so the plugin is the one in this
file and not a module of the same name found on a path the repository sets:

    python -B -I gateplugin.py <folder to put on the path, or ""> <pytest arguments>

`-I` keeps the working directory and the PYTHON* variables off the path, so `pytest` comes from
the environment; the plugin is passed to pytest as an object, so nothing is imported by name; and
the checkout's own folder goes on the path only after that.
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
    parser.addoption("--gate-results", default=None)


def pytest_configure(config: Any) -> None:
    global _file
    path = config.getoption("--gate-results")
    if path is None:
        raise RuntimeError("--gate-results names the file the outcomes are written to")
    _file = Path(path).open("a", encoding="utf-8")  # noqa: SIM115


def pytest_runtest_logreport(report: Any) -> None:
    if report.failed:
        _write("failed", report.nodeid)
    elif report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
        _write("passed", report.nodeid)


def pytest_collectreport(report: Any) -> None:
    if report.failed:
        _write("failed", report.nodeid)


if __name__ == "__main__":
    import sys

    import pytest

    folder, *arguments = sys.argv[1:]
    if folder:
        sys.path.insert(0, folder)
    sys.exit(pytest.main(arguments, plugins=[sys.modules[__name__]]))
