"""The merge guard lets a clean plain merge through and refuses everything else."""

import pytest

from damascus.merge_guard import merge_target, problems


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("gh pr merge 27 --merge", (["--merge"], "27")),
        ("gh pr merge --merge", (["--merge"], None)),
        ("cd x && gh pr merge 5 --admin --merge && echo done", (["--admin", "--merge"], "5")),
        (
            "gh pr merge https://github.com/o/r/pull/9 --squash",
            (["--squash"], "https://github.com/o/r/pull/9"),
        ),
        ("gh pr view 27", None),
        ("echo gh pr merge", None),
        ("gh pr merge 'unterminated", None),
    ],
)
def test_the_merge_in_a_command_is_found(command: str, expected: object) -> None:
    assert merge_target(command) == expected


def test_a_clean_plain_merge_passes() -> None:
    assert problems(["--merge"], ["src/damascus/pr.py", "tests/test_pr.py"], "+x\n", True) == []


@pytest.mark.parametrize(
    ("flags", "paths", "diff", "green"),
    [
        ([], ["src/x.py"], "", True),  # not an explicit plain merge
        (["--merge", "--admin"], ["src/x.py"], "", True),
        (["--squash"], ["src/x.py"], "", True),
        (["--merge"], ["src/x.py"], "", False),  # a check failing or pending
        (["--merge"], ["src/damascus/gate.py"], "", True),
        (["--merge"], [".github/workflows/ci.yml"], "", True),
        (["--merge"], ["tests/conftest.py"], "", True),
        (["--merge"], ["AGENTS.md"], "", True),
        (["--merge"], ["claude.md"], "", True),
        (["--merge"], ["thoughts/plans/01.md"], "-| 3.3 | x | \\[APPROVED\\] a |\n", True),
        (["--merge"], ["thoughts/plans/01.md"], "-| 3.3 | x | [AUTONOMOUS] a |\n", True),
    ],
)
def test_every_broken_condition_is_refused(
    flags: list[str], paths: list[str], diff: str, green: bool
) -> None:
    assert problems(flags, paths, diff, green)


def test_a_gate_answered_under_delegation_is_not_a_removed_gate() -> None:
    diff = (
        "-| 3.3 | x | \\[NEEDS APPROVAL\\] q |\n"
        "+| 3.3 | x | \\[APPROVED\\] a (decided under delegation) |\n"
    )
    assert problems(["--merge"], ["thoughts/plans/01.md"], diff, True) == []
