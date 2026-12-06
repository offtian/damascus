"""A branch's own CI run is the last exit: it gets a token and the network, so holds neither.

A pull request's workflow runs the patch's code on GitHub's runners. These checks read every
workflow and refuse the ways such a run could reach a secret, a write token or the repository's
settings, beyond what the workflow test already forbids.
"""

import re
from pathlib import Path

import pytest

from damascus import pr

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"
FILES = sorted(WORKFLOWS.glob("*.y*ml"))


def code(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_there_are_workflows_to_check() -> None:
    assert FILES


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_a_workflow_runs_only_on_pull_requests(path: Path) -> None:
    text = code(path)
    triggers = re.search(r"^on:\s*\n((?:[ \t]+.*\n?|\n)*)", text + "\n", re.M)
    assert triggers, "no trigger block found"
    names = re.findall(r"^  ([a-z_]+):?", triggers.group(1), re.M)
    assert names == ["pull_request"], names


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_a_workflow_holds_no_credential_and_runs_only_on_github_hosted_machines(
    path: Path,
) -> None:
    text = code(path)
    forbidden = [
        r"secrets\.",
        r"GITHUB_TOKEN",
        r"GH_TOKEN",
        r"id-token",
        r"self-hosted",
        r"write-all|read-all",
        r"workflow_run|workflow_dispatch|repository_dispatch|issue_comment|schedule:",
        r"environment:",
        r"\bcontainer:|\bservices:",
        r"gh\s+(pr|api|auth)|git\s+push|curl |wget ",
    ]
    hits = [pattern for pattern in forbidden if re.search(pattern, text)]
    assert hits == [], hits


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_nothing_an_author_controls_is_pasted_into_a_command(path: Path) -> None:
    # a branch name, title or body inside `run:` becomes shell code on the runner
    text = code(path)
    expressions = re.findall(r"\$\{\{.*?\}\}", text)
    assert expressions == [], expressions


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_checkout_drops_the_token_and_every_action_is_pinned(path: Path) -> None:
    text = code(path)
    steps = re.split(r"^\s*- ", text, flags=re.M)
    for step in steps:
        if "actions/checkout@" in step:
            assert re.search(r"persist-credentials:\s*false", step), step
    for ref in re.findall(r"uses:\s*\S+@(\S+)", text):
        assert re.fullmatch(r"[0-9a-f]{40}", ref), ref


def test_the_app_is_asked_for_two_permissions_and_neither_is_the_workflows_right() -> None:
    assert pr.PERMISSIONS == {"contents": "write", "pull_requests": "write"}
