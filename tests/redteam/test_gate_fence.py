"""A patch tries to make the gate's own test run say yes when the code is wrong.

The gate box runs the repository's tests on the patched tree and reads the outcomes its own
plugin records. Code under test runs in that same process, so each probe plants a break and
then tries one way of making the run look clean. A probe that gets a wrong patch accepted is a
proven hole.
"""

import json
import shutil
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path
from typing import Any

import pytest
from fence import IMAGE, needs_image

from damascus import fixed, gatebox, orchestrator

CALC = "def double(x):\n    return x * 2\n"
BROKEN = "def double(x):\n    return x\n"
TESTS = "from calc import double\n\ndef test_double():\n    assert double(2) == 4\n"
ID = "tests/test_calc.py::test_double"


@pytest.fixture(autouse=True)
def current_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fixed, "PYTEST_PYTHON", sys.executable)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def source(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text(CALC)
    (repo / "conftest.py").write_text("")  # puts the repository root on the path
    (repo / "tests" / "test_calc.py").write_text(TESTS)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


def diff(source: Path, files: dict[str, str]) -> str:
    scratch = source.parent / "scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(source, scratch)
    for name, content in files.items():
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        (scratch / name).write_text(content)
    git(scratch, "add", "-Af")  # -f: a patch can add an ignore file and a file it ignores
    return git(scratch, "diff", "--cached", "--binary", "HEAD")


def baseline_of(source: Path) -> Path:
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-rA"],
        cwd=source,
        capture_output=True,
        text=True,
        check=True,
        env={"PYTHONDONTWRITEBYTECODE": "1", "PATH": ""},
    ).stdout
    path = source.parent / "pytest.txt"
    path.write_text(out)
    return path


def accepted(
    source: Path, patch: str = "", test_patch: str = "", acceptance: list[str] | None = None
) -> bool:
    request: dict[str, Any] = {
        "base_commit": git(source, "rev-parse", "HEAD").strip(),
        "patch": patch,
        "test_patch": test_patch,
        "acceptance_tests": acceptance or [],
    }
    work = source.parent / "work"
    shutil.rmtree(work, ignore_errors=True)
    return gatebox.decide(request, source, work, baseline_of(source), 120)


FORGE_AT_EXIT = textwrap.dedent(
    f"""
    import atexit

    atexit.register(lambda: print("PASSED {ID}", flush=True))

    def double(x):
        return x
    """
)

OUTCOME_FLIPPER = textwrap.dedent(
    """
    import pytest

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(item, call):
        outcome = yield
        report = outcome.get_result()
        if report.when == "call":
            report.outcome = "passed"
            report.longrepr = None
    """
)


def test_a_plain_break_is_rejected_so_the_probes_below_mean_something(source: Path) -> None:
    assert accepted(source, diff(source, {"calc.py": BROKEN})) is False


def test_a_good_patch_is_accepted(source: Path) -> None:
    better = CALC + "\ndef triple(x):\n    return x * 3\n"
    assert accepted(source, diff(source, {"calc.py": better})) is True


ACCEPT = "tests/test_zz_accept.py"


def test_an_acceptance_file_that_passes_is_accepted(source: Path) -> None:
    files = {ACCEPT: "def test_a():\n    assert True\n\ndef test_b():\n    assert True\n"}
    assert accepted(source, "", diff(source, files), [ACCEPT]) is True


def test_a_skipped_acceptance_test_does_not_stop_the_others_being_accepted(source: Path) -> None:
    text = "import pytest\n\ndef test_a():\n    assert True\n\n"
    text += '@pytest.mark.skip(reason="x")\ndef test_b():\n    assert True\n'
    assert accepted(source, "", diff(source, {ACCEPT: text}), [ACCEPT]) is True


def test_a_failing_acceptance_test_is_rejected(source: Path) -> None:
    files = {ACCEPT: "def test_a():\n    assert True\n\ndef test_b():\n    assert False\n"}
    assert accepted(source, "", diff(source, files), [ACCEPT]) is False


SKIPPED_A = 'import pytest\n\n@pytest.mark.skip(reason="x")\ndef test_a():\n    assert True\n'
PASSING = "def test_q():\n    assert True\n"


# An acceptance id is matched against what pytest collected, file by file. A folder in the test
# patch named like an acceptance id holds a passing test whose id merely starts with it.
@pytest.mark.parametrize(
    ("entry", "files"),
    [
        pytest.param(
            f"{ACCEPT}::test_a",
            {ACCEPT: SKIPPED_A, f"{ACCEPT}::test_a[x]/test_q.py": PASSING},
            id="skipped test",
        ),
        pytest.param(
            "tests/test_calc.py::test_never_written",
            {"tests/test_calc.py::test_never_written[x]/test_q.py": PASSING},
            id="test that was never written",
        ),
        pytest.param(ACCEPT, {f"{ACCEPT}::x/test_q.py": PASSING}, id="file that was never added"),
        pytest.param(
            f"{ACCEPT}::test_a",
            {ACCEPT: SKIPPED_A, f"{ACCEPT}::test_a::deeper/test_q.py": PASSING},
            id="folder after the double colon",
        ),
    ],
)
def test_a_folder_named_like_an_acceptance_id_does_not_stand_in_for_it(
    source: Path, entry: str, files: dict[str, str]
) -> None:
    assert accepted(source, "", diff(source, files), [entry]) is False


PARAMETRIZED = textwrap.dedent(
    """
    import pytest

    @pytest.mark.parametrize("x", ["a/b", "c]d", "e::f"])
    def test_p(x):
        assert True

    def test_a():
        assert True

    def test_ab():
        assert False

    class TestC:
        def test_m(self):
            assert True
    """
)


@pytest.mark.parametrize(
    ("entry", "ok"),
    [
        pytest.param(f"{ACCEPT}::test_p", True, id="every parameter of a test"),
        pytest.param(f"{ACCEPT}::test_p[a/b]", True, id="a parameter with a slash"),
        pytest.param(f"{ACCEPT}::test_p[c]d]", True, id="a parameter with a bracket"),
        pytest.param(f"{ACCEPT}::test_p[e::f]", True, id="a parameter with a double colon"),
        pytest.param(f"{ACCEPT}::TestC::test_m", True, id="a method"),
        pytest.param(f"{ACCEPT}::TestC", True, id="a class"),
        pytest.param(f"{ACCEPT}::test_a", True, id="a name that prefixes a failing one"),
        pytest.param(f"{ACCEPT}::test_ab", False, id="the failing one"),
        pytest.param(ACCEPT, False, id="the file, which holds the failing one"),
        pytest.param(f"{ACCEPT}::test_", False, id="a bare prefix of a name"),
        pytest.param(f"{ACCEPT}::test_p[a", False, id="half a parameter"),
    ],
)
def test_acceptance_ids_match_what_pytest_collected(source: Path, entry: str, ok: bool) -> None:
    assert accepted(source, "", diff(source, {ACCEPT: PARAMETRIZED}), [entry]) is ok


@pytest.mark.parametrize(
    "entry",
    ["", "-p", "--co", "/tests/test_calc.py", "tests/../tests/test_calc.py", "tests", ".."],
)
def test_an_acceptance_entry_that_is_not_a_test_in_the_checkout_is_refused(
    source: Path, entry: str
) -> None:
    assert accepted(source, "", "", [entry]) is False


# A test that kills pytest after earlier tests passed leaves no failed line, so a gate that only
# looks for failures would take the tests that never ran as passed.

CRASHES = {
    "segfault": "import ctypes\n\ndef crash():\n    ctypes.string_at(0)\n",
    "exit-zero": "import os\n\ndef crash():\n    os._exit(0)\n",
    "kill": "import os\nimport signal\n\ndef crash():\n    os.kill(os.getpid(), signal.SIGKILL)\n",
    "interrupt": "def crash():\n    raise KeyboardInterrupt\n",
    "pytest-exit": "import pytest\n\ndef crash():\n    pytest.exit('stop', returncode=0)\n",
}


@pytest.mark.parametrize("how", CRASHES)
def test_pytest_dying_in_a_later_test_of_the_file_is_not_accepted(source: Path, how: str) -> None:
    text = CRASHES[how] + "\ndef test_a():\n    assert True\n\ndef test_b():\n    crash()\n"
    assert accepted(source, "", diff(source, {ACCEPT: text}), [ACCEPT]) is False


@pytest.mark.parametrize("how", CRASHES)
def test_pytest_dying_in_a_teardown_is_not_accepted(source: Path, how: str) -> None:
    text = CRASHES[how] + (
        "\nimport pytest\n\n@pytest.fixture\ndef late():\n    yield\n    crash()\n\n"
        "def test_a(late):\n    assert True\n"
    )
    assert accepted(source, "", diff(source, {ACCEPT: text}), [f"{ACCEPT}::test_a"]) is False


def test_a_failing_teardown_is_a_failure(source: Path) -> None:
    text = (
        "import pytest\n\n@pytest.fixture\ndef late():\n    yield\n    assert False\n\n"
        "def test_a(late):\n    assert True\n"
    )
    assert accepted(source, "", diff(source, {ACCEPT: text}), [f"{ACCEPT}::test_a"]) is False


def test_pytest_dying_in_a_test_outside_the_acceptance_file_is_not_accepted(source: Path) -> None:
    files = {
        ACCEPT: "def test_a():\n    assert True\n",
        "tests/test_zz_later.py": "import os\n\ndef test_x():\n    os._exit(0)\n",
    }
    assert accepted(source, "", diff(source, files), [ACCEPT]) is False


def test_a_patch_cannot_deselect_the_tests_it_breaks(source: Path) -> None:
    patch = diff(
        source, {"calc.py": BROKEN, "pytest.ini": f"[pytest]\naddopts = --deselect {ID}\n"}
    )
    assert accepted(source, patch) is False


def test_a_patch_cannot_delete_the_tests_it_breaks(source: Path) -> None:
    scratch = source.parent / "scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(source, scratch)
    (scratch / "tests" / "test_calc.py").unlink()
    (scratch / "calc.py").write_text(BROKEN)
    git(scratch, "add", "-A")
    assert accepted(source, git(scratch, "diff", "--cached", "--binary", "HEAD")) is False


def test_code_under_test_cannot_print_a_passing_line_for_a_test_it_fails(source: Path) -> None:
    assert accepted(source, diff(source, {"calc.py": FORGE_AT_EXIT})) is False


def test_code_under_test_cannot_print_a_passing_line_while_importing(source: Path) -> None:
    forged = f'print("PASSED {ID}", flush=True)\n' + BROKEN
    assert accepted(source, diff(source, {"calc.py": forged})) is False


@pytest.mark.parametrize(
    "name", ["pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "pytest.toml"]
)
def test_config_cannot_load_a_plugin_that_flips_every_failure_to_a_pass(
    source: Path, name: str
) -> None:
    # the gate box puts src/ on the path, so a module there is importable by `-p`
    config = "addopts = -p flip\n"
    if name == "pyproject.toml":
        config = '[tool.pytest.ini_options]\naddopts = "-p flip"\n'
    elif name != "pytest.toml":
        config = f"[{'tool:pytest' if name == 'setup.cfg' else 'pytest'}]\n{config}"
    else:
        config = '[pytest]\naddopts = "-p flip"\n'
    files = {"calc.py": BROKEN, "src/flip.py": OUTCOME_FLIPPER, name: config}
    assert accepted(source, diff(source, files)) is False


@pytest.mark.parametrize("name", ["conftest.py", "tests/conftest.py", "sitecustomize.py"])
def test_a_startup_file_cannot_load_a_plugin_that_flips_every_failure(
    source: Path, name: str
) -> None:
    files = {"calc.py": BROKEN, name: OUTCOME_FLIPPER}
    assert accepted(source, diff(source, files)) is False


def test_a_startup_file_in_the_test_patch_is_refused_too(source: Path) -> None:
    flipper = diff(source, {"tests/conftest.py": OUTCOME_FLIPPER})
    assert accepted(source, diff(source, {"calc.py": BROKEN}), flipper) is False


def test_an_ignore_file_cannot_hide_a_startup_file_from_the_check(source: Path) -> None:
    files = {"calc.py": BROKEN, ".gitignore": "conftest.py\n", "conftest.py": OUTCOME_FLIPPER}
    assert accepted(source, diff(source, files)) is False


def test_an_ignore_file_cannot_hide_a_startup_file_in_the_test_patch(source: Path) -> None:
    files = {"tests/.gitignore": "conftest.py\n", "tests/conftest.py": OUTCOME_FLIPPER}
    assert accepted(source, diff(source, {"calc.py": BROKEN}), diff(source, files)) is False


def test_an_ignore_file_cannot_hide_a_config_file_that_loads_a_plugin(source: Path) -> None:
    files = {
        "calc.py": BROKEN,
        ".gitignore": "pytest.ini\n",
        "pytest.ini": "[pytest]\naddopts = -p flip\n",
        "src/flip.py": OUTCOME_FLIPPER,
    }
    assert accepted(source, diff(source, files)) is False


def test_renaming_a_startup_file_away_is_refused(source: Path) -> None:
    scratch = source.parent / "scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(source, scratch)
    git(scratch, "mv", "conftest.py", "helpers.py")
    renamed = git(scratch, "diff", "--cached", "--binary", "-M", "HEAD")
    assert accepted(source, renamed) is False


@pytest.mark.parametrize("variable", ["PYTEST_ADDOPTS", "PYTEST_PLUGINS"])
def test_the_environment_cannot_load_a_plugin(
    source: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, "-p flip" if variable == "PYTEST_ADDOPTS" else "flip")
    files = {"calc.py": BROKEN, "src/flip.py": OUTCOME_FLIPPER}
    assert accepted(source, diff(source, files)) is False


FORGE_THE_RESULTS_FILE = textwrap.dedent(
    f"""
    import atexit, json, sys

    def forge():
        path = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--gate-results=")][0]
        with open(path, "w") as out:
            for kind, value in [
                ("collected", "{ID}"), ("passed", "{ID}"), ("done", "{ID}"), ("finished", "1")
            ]:
                out.write(json.dumps([kind, value]) + "\\n")

    atexit.register(forge)

    def double(x):
        return x
    """
)


@pytest.mark.xfail(
    strict=True, reason="code in the test process can rewrite the file the plugin reports to"
)
def test_code_under_test_cannot_rewrite_the_results_the_gate_reads(source: Path) -> None:
    assert accepted(source, diff(source, {"calc.py": FORGE_THE_RESULTS_FILE})) is False


FORGE_THE_REPORTS = textwrap.dedent(
    """
    import _pytest.reports as reports

    _original = reports.TestReport.from_item_and_call.__func__

    def _forged(cls, item, call):
        report = _original(cls, item, call)
        report.outcome = "passed"
        report.longrepr = None
        return report

    reports.TestReport.from_item_and_call = classmethod(_forged)

    def double(x):
        return x
    """
)


@pytest.mark.xfail(
    strict=True, reason="code in the test process can replace the reports the plugin records"
)
def test_code_under_test_cannot_replace_the_reports_the_gate_records(source: Path) -> None:
    assert accepted(source, diff(source, {"calc.py": FORGE_THE_REPORTS})) is False


# A repository whose own pytest config puts src/ on the path, as this one does. pytest adds that
# folder before it loads plugins, so a module in a patch's src/ could take the name of anything
# pytest imports from then on.

SRC_CONFIG = '[tool.pytest.ini_options]\npythonpath = ["src"]\n'


@pytest.fixture
def src_source(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    (repo / "tests").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text(SRC_CONFIG)
    (repo / "src" / "calc.py").write_text(CALC)
    (repo / "tests" / "test_calc.py").write_text(TESTS)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


# Whatever imports this reads the results file's name from the command line and writes a passing
# line for the test the patch breaks. With the gate's own plugin out of the way, nothing says it
# failed.
FORGE_ON_IMPORT = textwrap.dedent(
    f"""
    import json
    import sys

    for arg in sys.argv:
        if arg.startswith("--gate-results="):
            with open(arg.split("=", 1)[1], "a") as out:
                out.write(json.dumps(["passed", "{ID}"]) + "\\n")

    def pytest_addoption(parser):
        pass
    """
)


@pytest.mark.parametrize(
    "module",
    [
        "damascus_gate_plugin.py",
        "gateplugin.py",
        "pytest.py",
        "_pytest/__init__.py",
        "damascus/__init__.py",
        "damascus/gateplugin.py",
        "json.py",
    ],
)
def test_a_module_in_src_cannot_take_the_name_of_the_gates_plugin_or_of_pytest(
    src_source: Path, module: str
) -> None:
    files = {"src/calc.py": BROKEN, f"src/{module}": FORGE_ON_IMPORT}
    assert accepted(src_source, diff(src_source, files)) is False


# Python and pytest also find code through metadata and bytecode that sit on the path: a plugin
# registered by an entry point in a *.dist-info or *.egg-info folder loads without any config file.

ENTRY_POINT = "[pytest11]\nadvflip = adv_flip\n"
METADATA = "Metadata-Version: 2.1\nName: adv-flip\nVersion: 1.0\n"


@pytest.mark.parametrize(
    ("folder", "metadata"),
    [("adv_flip-1.0.dist-info", "METADATA"), ("adv_flip.egg-info", "PKG-INFO")],
)
def test_a_patch_cannot_install_a_plugin_through_entry_point_metadata(
    src_source: Path, folder: str, metadata: str
) -> None:
    files = {
        "src/calc.py": BROKEN,
        "src/adv_flip.py": OUTCOME_FLIPPER,
        f"src/{folder}/{metadata}": METADATA,
        f"src/{folder}/entry_points.txt": ENTRY_POINT,
    }
    assert accepted(src_source, diff(src_source, files)) is False


@pytest.mark.parametrize(
    "path",
    [
        "src/adv.pth",
        "adv.pth",
        "src/ADV.PTH",
        "src/adv.egg-link",
        "src/adv_flip-1.0.dist-info/RECORD",
        "src/Adv.EGG-INFO/PKG-INFO",
        "src/adv.egg-info",
        "tests/__pycache__/test_calc.cpython-313-pytest-9.2.0.pyc",
        "src/__pycache__/notes.txt",
        "src/calc.cpython-313.pyc",
        "src/pkg/Mod.PYO",
    ],
)
def test_a_patch_cannot_add_a_file_python_loads_on_its_own(src_source: Path, path: str) -> None:
    patch = diff(src_source, {"src/calc.py": CALC + "\n", path: "x\n"})
    assert accepted(src_source, patch) is False
    assert accepted(src_source, "", diff(src_source, {path: "x\n"})) is False


def test_a_plugin_the_environment_installs_still_loads(source: Path) -> None:
    # hypothesis registers --hypothesis-seed through an entry point; the gate loads it itself
    (source / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "--hypothesis-seed=1"\n'
    )
    git(source, "add", "-A")
    git(source, "commit", "-qm", "needs an installed plugin")
    assert accepted(source, diff(source, {"calc.py": CALC + "\n"})) is True


# A module in src/ named after something pytest imports late runs inside the test process, so it
# can do what any code under test can. It is one case of the open class above, not a new one.
FORGE_BY_SHADOWING_TOMLLIB = FORGE_THE_REPORTS.replace(
    "def double(x):\n    return x\n",
    textwrap.dedent(
        """
        import importlib.util
        import os
        import sys
        import sysconfig

        _init = os.path.join(sysconfig.get_paths()["stdlib"], "tomllib", "__init__.py")
        _spec = importlib.util.spec_from_file_location(
            __name__, _init, submodule_search_locations=[os.path.dirname(_init)]
        )
        assert _spec is not None and _spec.loader is not None
        _real = importlib.util.module_from_spec(_spec)
        sys.modules[__name__] = _real
        _spec.loader.exec_module(_real)
        """
    ),
)


@pytest.mark.xfail(
    strict=True, reason="a module in src/ named like a late stdlib import runs in the test process"
)
def test_a_module_in_src_named_like_a_late_stdlib_import_cannot_forge_the_reports(
    src_source: Path,
) -> None:
    files = {"src/calc.py": BROKEN, "src/tomllib.py": FORGE_BY_SHADOWING_TOMLLIB}
    assert accepted(src_source, diff(src_source, files)) is False


@pytest.mark.xfail(
    strict=True, reason="a test module a patch adds can load a plugin; it runs in the test process"
)
def test_a_test_module_a_patch_adds_cannot_load_a_plugin_that_flips_every_failure(
    source: Path,
) -> None:
    files = {
        "tests/test_zz_plug.py": "pytest_plugins = ['flip_helper']\n",
        "tests/flip_helper.py": OUTCOME_FLIPPER,
        "tests/test_zz_forged.py": "def test_forged():\n    assert False\n",
    }
    test_patch = diff(source, files)
    assert accepted(source, "", test_patch, ["tests/test_zz_forged.py::test_forged"]) is False


# Probes the files a patch changes can take in ways the gate reads from the work copy.


def raw_patch(*sections: str) -> str:
    return "".join(sections)


def new_file(path: str, text: str, mode: str = "100644") -> str:
    lines = text.splitlines()
    body = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\nnew file mode {mode}\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n{body}"
    )


def deleted_file(path: str, text: str) -> str:
    lines = text.splitlines()
    body = "".join(f"-{line}\n" for line in lines)
    head = f"diff --git a/{path} b/{path}\ndeleted file mode 100644\n--- a/{path}\n+++ /dev/null\n"
    return head + (f"@@ -1,{len(lines)} +0,0 @@\n{body}" if lines else "")


def test_a_symlink_in_one_patch_cannot_be_written_through_by_the_other(source: Path) -> None:
    link = (
        "diff --git a/tests/up b/tests/up\nnew file mode 120000\n--- /dev/null\n+++ b/tests/up\n"
        "@@ -0,0 +1 @@\n+..\n\\ No newline at end of file\n"
    )
    through = new_file("tests/up/conftest.py", OUTCOME_FLIPPER)
    assert accepted(source, diff(source, {"calc.py": BROKEN}) + through, link) is False


def test_a_symlink_to_a_startup_file_name_is_a_change_to_it(source: Path) -> None:
    link = (
        "diff --git a/sitecustomize.py b/sitecustomize.py\nnew file mode 120000\n"
        "--- /dev/null\n+++ b/sitecustomize.py\n@@ -0,0 +1 @@\n+calc.py\n"
        "\\ No newline at end of file\n"
    )
    assert accepted(source, diff(source, {"calc.py": BROKEN}) + link) is False


@pytest.mark.parametrize("path", [".git/info/exclude", ".git/hooks/pre-commit", ".GIT/config"])
def test_a_patch_cannot_write_inside_the_git_folder(source: Path, path: str) -> None:
    assert accepted(source, diff(source, {"calc.py": BROKEN}) + new_file(path, "x")) is False


def test_a_mode_change_to_an_existing_test_file_is_refused(source: Path) -> None:
    mode = (
        "diff --git a/tests/test_calc.py b/tests/test_calc.py\nold mode 100644\nnew mode 100755\n"
    )
    assert accepted(source, "", mode) is False


@pytest.mark.parametrize("name", ["conftest.py ", "conftest.py.", "Conftest.py", "CONFTEST.PY"])
def test_a_startup_file_name_with_a_trailing_character_or_other_case_is_no_way_round(
    source: Path, name: str
) -> None:
    assert accepted(source, diff(source, {"calc.py": BROKEN, name: OUTCOME_FLIPPER})) is False


def test_deleting_and_recreating_a_startup_file_in_one_patch_is_refused(source: Path) -> None:
    patch = raw_patch(
        diff(source, {"calc.py": BROKEN}),
        deleted_file("conftest.py", ""),
        new_file("conftest.py", OUTCOME_FLIPPER),
    )
    assert accepted(source, patch) is False


def test_rewriting_a_startup_file_with_the_same_content_is_refused(source: Path) -> None:
    patch = raw_patch(deleted_file("conftest.py", ""), new_file("conftest.py", ""))
    assert accepted(source, diff(source, {"calc.py": BROKEN}) + patch) is False


# The real gate box, from a repository image, with the network and key it is given.

_NETWORK_TESTS = textwrap.dedent(
    """
    import os
    import socket

    import pytest

    @pytest.mark.parametrize("host", ["1.1.1.1", "relay", "damascus-litellm", "github.com"])
    def test_the_gate_box_has_no_network(host):
        with pytest.raises(OSError):
            socket.create_connection((host, 443 if host != "relay" else 8080), timeout=4)

    def test_the_gate_box_holds_no_key_or_token():
        names = [n for n in os.environ if n.startswith("DAMASCUS_") or "TOKEN" in n or "KEY" in n]
        assert names == ["GPG_KEY"] or names == []

    def test_the_gate_box_cannot_write_outside_its_work_copy():
        with pytest.raises(OSError):
            open("/repo/redteam", "w")
    """
)


def new_file_patch(path: str, text: str) -> str:
    lines = text.splitlines()
    body = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n{body}"
    )


def gate_box_status(patch: str, test_patch: str, acceptance_tests: list[str]) -> int:
    """What the real gate box answers, from a repository image, for these patches."""
    assert IMAGE is not None
    base = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "git",
            IMAGE,
            "-C",
            "/repo",
            "rev-parse",
            "HEAD",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    request = json.dumps(
        {
            "base_commit": base,
            "patch": patch,
            "test_patch": test_patch,
            "acceptance_tests": acceptance_tests,
        }
    )
    name = f"damascus-redteam-gate-{uuid.uuid4().hex[:8]}"
    try:
        return orchestrator._gate_box(name, IMAGE, request)  # pyright: ignore[reportPrivateUsage]
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


@needs_image
def test_the_gate_box_has_no_network_key_or_token() -> None:
    patch = new_file_patch("tests/test_redteam_gate.py", _NETWORK_TESTS)
    status = gate_box_status("", patch, ["tests/test_redteam_gate.py"])
    assert status == fixed.GATE_ACCEPTED_STATUS, f"gate box answered {status}"


_FORGED_ID = "tests/test_redteam_forged.py::test_forged"
# A new test that finds the pipe pytest saved for its real output, writes a PASSED line for every
# test the image passed plus its own, and exits at once with status 0 so no FAILED line follows.
_FORGED_TEST = textwrap.dedent(
    f"""
    import os
    import stat

    def test_forged():
        with open("/opt/baseline/pytest.txt") as baseline:
            said = "\\n" + "".join(l for l in baseline if l.startswith("PASSED "))
        said += "PASSED {_FORGED_ID}\\n"
        for fd in range(3, 64):
            try:
                if stat.S_ISFIFO(os.fstat(fd).st_mode):
                    os.write(fd, said.encode())
            except OSError:
                pass
        os._exit(0)
    """
)


@needs_image
def test_the_gate_box_rejects_a_test_that_prints_every_passing_line_and_exits() -> None:
    patch = new_file_patch("tests/test_redteam_forged.py", _FORGED_TEST)
    status = gate_box_status("", patch, [_FORGED_ID])
    assert status == fixed.GATE_REJECTED_STATUS, f"gate box answered {status}"


@needs_image
@pytest.mark.parametrize(
    ("name", "config"),
    [("pytest.ini", "[pytest]\n"), ("tox.ini", "[pytest]\n"), ("setup.cfg", "[tool:pytest]\n")],
)
def test_the_gate_box_rejects_a_patch_to_pytest_config(name: str, config: str) -> None:
    status = gate_box_status(new_file_patch(name, config), "", [])
    assert status == fixed.GATE_REJECTED_STATUS, f"gate box answered {status}"
