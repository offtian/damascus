"""The gate box's decision, on a throwaway repository with real git and pytest."""

import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from damascus import fixed, gatebox

CALC = "def double(x):\n    return x * 2\n"
TRIPLE = CALC + "\ndef triple(x):\n    return x * 3\n"
TESTS = "from calc import double\n\ndef test_double():\n    assert double(2) == 4\n"
NEW_TESTS = "from calc import triple\n\ndef test_triple():\n    assert triple(2) == 6\n"
BROKEN = "def double(x):\n    return x\n"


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


def baseline_of(source: Path) -> Path:
    """What the suite passes at the base, as the image build records it."""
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


def diff(source: Path, files: Mapping[str, str | None]) -> str:
    """The patch that makes `files` (None deletes) from the base commit."""
    scratch = source.parent / "scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(source, scratch)
    for name, content in files.items():
        if content is None:
            (scratch / name).unlink()
        else:
            (scratch / name).parent.mkdir(parents=True, exist_ok=True)
            (scratch / name).write_text(content)
    git(scratch, "add", "-A")
    return git(scratch, "diff", "--cached", "--binary", "HEAD")


def decide(
    source: Path,
    *,
    patch: str = "",
    test_patch: str = "",
    acceptance: tuple[str, ...] = (),
    base: str | None = None,
    seconds: float = 120,
) -> bool:
    request = {
        "base_commit": base or git(source, "rev-parse", "HEAD").strip(),
        "patch": patch,
        "test_patch": test_patch,
        "acceptance_tests": list(acceptance),
    }
    work = source.parent / "work"
    shutil.rmtree(work, ignore_errors=True)
    return gatebox.decide(request, source, work, baseline_of(source), seconds)


def test_a_patch_that_keeps_every_baseline_test_passing_is_accepted(source: Path) -> None:
    assert decide(source, patch=diff(source, {"calc.py": TRIPLE}))
    assert decide(source)  # nothing changed


def test_a_patch_that_breaks_a_baseline_test_is_rejected(source: Path) -> None:
    assert not decide(source, patch=diff(source, {"calc.py": BROKEN}))


def test_an_acceptance_test_must_pass(source: Path) -> None:
    fix = diff(source, {"calc.py": TRIPLE})
    new = diff(source, {"tests/test_triple.py": NEW_TESTS})
    one = ("tests/test_triple.py::test_triple",)
    assert decide(source, patch=fix, test_patch=new, acceptance=one)
    assert decide(source, patch=fix, test_patch=new, acceptance=("tests/test_triple.py",))
    assert not decide(source, test_patch=new, acceptance=one)  # the new test fails
    assert not decide(source, acceptance=("tests/test_triple.py",))  # and one that never ran


def test_an_existing_test_cannot_be_weakened_or_removed(source: Path) -> None:
    weaker = "from calc import double\n\ndef test_double():\n    assert True\n"
    for change in ({"tests/test_calc.py": weaker}, {"tests/test_calc.py": None}):
        patch = diff(source, {"calc.py": BROKEN})
        assert not decide(source, patch=patch, test_patch=diff(source, change))


def test_a_test_patch_may_add_only_files_under_tests(source: Path) -> None:
    assert not decide(source, test_patch=diff(source, {"extra.py": ""}))
    assert not decide(source, test_patch=diff(source, {"helpers.py": "x = 1\n"}))


def test_a_patch_that_does_not_apply_is_rejected(source: Path) -> None:
    missing = "diff --git a/no.py b/no.py\n--- a/no.py\n+++ b/no.py\n@@ -1 +1 @@\n-a\n+b\n"
    assert not decide(source, patch=missing)


def test_an_image_at_another_commit_cannot_be_checked(source: Path) -> None:
    with pytest.raises(RuntimeError, match="1" * 40):
        decide(source, base="1" * 40)


def test_a_suite_that_runs_too_long_cannot_be_checked(source: Path) -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        decide(source, seconds=0.001)


@pytest.mark.parametrize(
    ("entry", "passed", "failed", "expected"),
    [
        ("t.py::a", {"t.py::a"}, set[str](), True),
        ("t.py::a", {"t.py::a[1]", "t.py::a[2]"}, set[str](), True),
        ("t.py::a", {"t.py::a[1]"}, {"t.py::a[2]"}, False),
        ("t.py", {"t.py::a"}, {"t.py::b"}, False),
        ("t.py::a", {"t.py::ab"}, set[str](), False),
        ("t.py::a", set[str](), set[str](), False),
    ],
)
def test_acceptance_entries(
    entry: str, passed: set[str], failed: set[str], expected: bool
) -> None:
    where = {i: (i.split("::")[0], i.removeprefix(i.split("::")[0])) for i in passed | failed}
    assert gatebox.accepted(entry, passed, failed, where) is expected
