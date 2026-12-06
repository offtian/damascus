"""The spec reviewer, driven by a scripted model through the real Agents SDK runner."""

import asyncio
import itertools
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import agents
import pytest
from agents.exceptions import ModelBehaviorError
from test_dev import BROKEN, FIXED, Scripted, call, git, reply, say

from damascus.agents import reviewer

BASE = "7" * 40


@pytest.fixture(autouse=True)
def quiet_sdk() -> Iterator[None]:
    agents.set_tracing_disabled(True)
    yield
    agents.set_tracing_disabled(False)  # other tests turn tracing on and read the spans


@pytest.fixture
def source(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    repo.mkdir()
    (repo / "calc.py").write_text(BROKEN)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


def patch_of(source: Path) -> str:
    scratch = source.parent / "scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    subprocess.run(["git", "clone", "-q", str(source), str(scratch)], check=True)
    (scratch / "calc.py").write_text(FIXED)
    done = subprocess.run(
        ["git", "diff", "--binary"], cwd=scratch, check=True, capture_output=True, text=True
    )
    return done.stdout  # not stripped: a patch ends with a newline


def request_for(source: Path, **update: Any) -> dict[str, Any]:
    request: dict[str, Any] = {
        "base_commit": git(source, "rev-parse", "HEAD").strip(),
        "spec": "median of an even count is the mean of the middle two",
        "acceptance_tests": ["tests/test_calc.py"],
        "patch": patch_of(source),
        "test_patch": "",
        "tests": {"passed": 2, "failed": 0, "errors": 0},
    }
    return request | update


def run_review(source: Path, request: dict[str, Any], model: Scripted) -> dict[str, str]:
    repo = source.parent / "review"
    shutil.rmtree(repo, ignore_errors=True)
    return asyncio.run(reviewer.review(request, model, source=source, repo=repo))


def test_the_submitted_verdict_and_reasons_come_back(source: Path) -> None:
    model = Scripted(
        [
            reply(call("read_file", path="calc.py")),
            reply(call("submit_review", verdict="SEND_BACK", reasons="no test covers it")),
            reply(say("unreachable")),
        ]
    )
    answer = run_review(source, request_for(source), model)
    assert answer == {"verdict": "SEND_BACK", "reasons": "no test covers it"}
    assert model.asked == 2  # the run stops at the verdict


def test_a_reviewer_that_answers_in_prose_is_reminded_to_submit(source: Path) -> None:
    model = Scripted(
        [
            reply(say("The patch looks wrong to me.")),
            reply(call("submit_review", verdict="SEND_BACK", reasons="it looks wrong")),
        ]
    )
    answer = run_review(source, request_for(source), model)
    assert answer["verdict"] == "SEND_BACK" and model.asked == 2


def test_the_reviewer_reads_the_patched_files(source: Path) -> None:
    seen: list[str] = []

    class Reading(Scripted):
        async def get_response(self, *args: Any, **kwargs: Any) -> Any:
            seen.append(str(kwargs.get("input", args[1])))
            return await super().get_response(*args, **kwargs)

    model = Reading(
        [
            reply(call("read_file", path="calc.py")),
            reply(call("submit_review", verdict="APPROVE", reasons="fine")),
        ]
    )
    run_review(source, request_for(source), model)
    assert "(xs[mid - 1] + xs[mid]) / 2" in seen[-1]  # the file as patched


@pytest.mark.parametrize(
    "attempt",
    [call("write_file", path="calc.py", content="x"), call("run_tests", ids=[])],
)
def test_there_is_no_way_to_write_or_run_anything(source: Path, attempt: Any) -> None:
    model = Scripted(
        [reply(attempt), reply(call("submit_review", verdict="APPROVE", reasons="ok"))]
    )
    with pytest.raises(ModelBehaviorError, match="not found"):
        run_review(source, request_for(source), model)
    assert (source.parent / "review" / "calc.py").read_text() == FIXED


def test_a_verdict_outside_the_three_is_not_accepted(source: Path) -> None:
    model = Scripted(
        itertools.chain(
            [reply(call("submit_review", verdict="LGTM", reasons="ship it"))],
            itertools.repeat(reply(say("no verdict"))),
        )
    )
    with pytest.raises(RuntimeError, match="without a verdict"):
        run_review(source, request_for(source), model)


def test_a_reviewer_that_never_decides_raises(source: Path) -> None:
    model = Scripted(itertools.repeat(reply(call("list_files", directory="."))))
    with pytest.raises(RuntimeError, match="without a verdict"):
        run_review(source, request_for(source), model)


def test_a_patch_that_does_not_apply_or_an_image_at_another_commit_raises(source: Path) -> None:
    missing = "diff --git a/no.py b/no.py\n--- a/no.py\n+++ b/no.py\n@@ -1 +1 @@\n-a\n+b\n"
    with pytest.raises(RuntimeError, match="does not apply"):
        run_review(source, request_for(source, patch=missing), Scripted([]))
    with pytest.raises(RuntimeError, match="not " + BASE):
        run_review(source, request_for(source, base_commit=BASE), Scripted([]))


def test_a_request_survives_encoding_and_a_huge_patch_is_refused() -> None:
    request = {"spec": "s", "patch": "x" * 500}
    assert reviewer.decode(reviewer.encode(request)) == request
    # random text does not compress, so this is as large as the argument allows
    import secrets

    with pytest.raises(ValueError, match="too large"):
        reviewer.encode({"patch": secrets.token_hex(200_000)})
