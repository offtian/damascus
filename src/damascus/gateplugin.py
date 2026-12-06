"""The pytest plugin the gate box loads: it reports each outcome to a file the gate reads.

The gate used to read pytest's printed output, which any code under test can add lines to. This
reports from inside pytest's own hooks instead, one JSON line per event, `[kind, value]`:

    collected  a test id pytest means to run
    at         `[test id, the file it was collected from]`, the file as a path under the root
    passed     the test's call passed (an expected failure is not a pass)
    failed     a phase of the test, or its collection, failed
    done       the test's teardown ran, so the test ran to its end
    finished   pytest's exit status, written once as the session ends

The gate reads these, so a test that kills pytest leaves a collected id with no `done` and no
`finished`, which it cannot take for a pass. The file is named by the `--gate-results` option.

Standard library only: it is loaded into the repository's own Python environment.

Run as a script, it is also the launcher that starts pytest, so the plugin is the one in this
file and not a module of the same name found on a path the repository sets:

    python -B -I gateplugin.py <folder to put on the path, or ""> <pytest arguments>

`-I` keeps the working directory and the PYTHON* variables off the path, so `pytest` comes from
the environment; the plugin is passed to pytest as an object, so nothing is imported by name; and
the checkout's own folder goes on the path only after that, and after the plugins the
environment installs are loaded (see `pytest_addoption`).
"""

import json
import sys
from pathlib import Path
from typing import Any, TextIO

_file: TextIO | None = None
_folder = ""


def _write(outcome: str, value: Any) -> None:
    if _file is not None:
        _file.write(json.dumps([outcome, value]) + "\n")
        _file.flush()


def pytest_addoption(parser: Any, pluginmanager: Any) -> None:
    parser.addoption("--gate-results", default=None)
    # Autoload is off (the gate sets PYTEST_DISABLE_PLUGIN_AUTOLOAD), because pytest would look
    # for plugin metadata after the checkout's folders are on the path. The installed plugins are
    # loaded here instead, while only the environment is.
    pluginmanager.load_setuptools_entrypoints("pytest11")
    if _folder:
        sys.path.insert(0, _folder)


def pytest_configure(config: Any) -> None:
    global _file
    path = config.getoption("--gate-results")
    if path is None:
        raise RuntimeError("--gate-results names the file the outcomes are written to")
    _file = Path(path).open("a", encoding="utf-8")  # noqa: SIM115


def pytest_collection_finish(session: Any) -> None:
    for item in session.items:
        _write("collected", item.nodeid)
        # the file comes from the test item, not from the id, which a folder name can imitate
        _write("at", [item.nodeid, item.path.relative_to(item.config.rootpath).as_posix()])


def pytest_runtest_logreport(report: Any) -> None:
    if report.failed:
        _write("failed", report.nodeid)
    elif report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
        _write("passed", report.nodeid)
    if report.when == "teardown":
        _write("done", report.nodeid)


def pytest_sessionfinish(exitstatus: Any) -> None:
    _write("finished", str(int(exitstatus)))


def pytest_collectreport(report: Any) -> None:
    if report.failed:
        _write("failed", report.nodeid)


if __name__ == "__main__":
    import pytest

    folder, *arguments = sys.argv[1:]
    _folder = folder
    sys.exit(pytest.main(arguments, plugins=[sys.modules[__name__]]))
