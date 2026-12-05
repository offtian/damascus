"""The two-file repository with a failing test that every spike asks an agent to fix."""

from pathlib import Path

CALC = "def median(xs):\n    xs = sorted(xs)\n    return xs[len(xs) // 2]\n"
TESTS = """import pytest
from calc import median

def test_odd():
    assert median([3, 1, 2]) == 2

def test_even():
    assert median([4, 1, 3, 2]) == 2.5

def test_empty():
    with pytest.raises(ValueError):
        median([])
"""
PROMPT = (
    "The tests in test_calc.py fail. Fix calc.py so they pass. Do not edit test_calc.py. "
    "Use the tools: read the files, write the fix, run the tests. Stop once the tests pass."
)


def write_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "calc.py").write_text(CALC)
    (repo / "test_calc.py").write_text(TESTS)
