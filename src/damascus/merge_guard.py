"""A hook that refuses `gh pr merge` unless the pull request meets the merge conditions.

Claude Code runs it before each shell command and passes the command as JSON on stdin. Exit
status 2 blocks the command and shows stderr to the agent; any other status lets it run. A
command that is not a merge is let through at once.

The conditions are the ones in AGENTS.md: a plain merge commit, no bypass, every check green, no
protected path, no `AGENTS.md` or `CLAUDE.md`, and no removal of a gate the user set. The
protected-path rule is the orchestrator's own, so the two cannot drift apart.
"""

import json
import re
import shlex
import subprocess
import sys
from collections.abc import Sequence

from damascus.orchestrator import _is_protected  # pyright: ignore[reportPrivateUsage]

USER_ONLY = ("agents.md", "claude.md")
REMOVED_GATE = re.compile(r"^-.*\\?\[(APPROVED|AUTONOMOUS)\\?\]")


SEPARATORS = (";", "&&", "||", "|", "&")


def merge_target(command: str) -> tuple[list[str], str | None] | None:
    """The flags and the PR argument of a `gh pr merge` that the command runs, else None."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return None
    for start in range(len(words) - 2):
        runs = start == 0 or words[start - 1] in SEPARATORS
        if runs and words[start : start + 3] == ["gh", "pr", "merge"]:
            rest: list[str] = []
            for word in words[start + 3 :]:
                if word in SEPARATORS:
                    break
                rest.append(word)
            flags = [word for word in rest if word.startswith("-")]
            return flags, next((word for word in rest if not word.startswith("-")), None)
    return None


def problems(
    flags: Sequence[str], paths: Sequence[str], diff: str, checks_green: bool
) -> list[str]:
    found: list[str] = []
    if "--merge" not in flags and "-m" not in flags:
        found.append("use a plain merge commit: gh pr merge --merge")
    found += [
        f"{flag} is not allowed" for flag in flags if flag in ("--admin", "--squash", "--rebase")
    ]
    if not checks_green:
        found.append("a required check is failing or pending")
    for path in paths:
        if _is_protected(path) or path.casefold() in USER_ONLY:
            found.append(f"{path} is the user's to change")
    if any(REMOVED_GATE.match(line) for line in diff.splitlines()):
        found.append("the diff removes an APPROVED or AUTONOMOUS gate")
    return found


def gh(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False, timeout=120)


def main() -> int:
    command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
    target = merge_target(command)
    if target is None:
        return 0
    flags, pr = target
    which = [pr] if pr else []
    names = gh("pr", "diff", *which, "--name-only")
    diff = gh("pr", "diff", *which)
    checks = gh("pr", "checks", *which)
    if names.returncode or diff.returncode:
        print("merge refused: could not read the pull request's diff", file=sys.stderr)
        return 2
    found = problems(flags, names.stdout.splitlines(), diff.stdout, checks.returncode == 0)
    if found:
        print("merge refused:\n- " + "\n- ".join(found), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
