import tomllib

import pytest

from damascus.evalset import Candidate, Outcomes, Status, classify, parse_log, task_files
from damascus.scoring import AGENT_DIFF

BASE, MERGE = "a" * 40, "b" * 40


def _log(subject: str, *changes: str) -> str:
    raw = "".join(f":100644 100644 111 222 {c}\n" for c in changes)
    return f"@{MERGE} 2026-07-02T10:00:00+00:00 {BASE} {subject}\n\n{raw}"


SOURCE, TEST = "M\tsrc/agents/run.py", "A\ttests/sandbox/test_run.py"


@pytest.mark.parametrize(
    ("log", "files"),
    [
        (_log("fix: x (#12)", SOURCE, TEST), [("tests/sandbox/test_run.py",)]),
        (_log("fix: x (#12)", SOURCE), []),
        (_log("fix: x (#12)", TEST), []),
        (_log("fix: x (#12)", SOURCE, "D\ttests/test_old.py"), []),
        (_log("fix: x (#12)", SOURCE, TEST, "M\tuv.lock"), []),
        (_log("direct push", SOURCE, TEST), []),
    ],
)
def test_parse_log_keeps_prs_that_change_source_and_tests(
    log: str, files: list[tuple[str, ...]]
) -> None:
    assert [c.test_files for c in parse_log(log)] == files


CANDIDATE = parse_log(_log("fix: x (#12)", SOURCE, TEST))[0]
P, F, S = "passed", "failed", "skipped"


def _classify(before: list[dict[str, str]], after: list[dict[str, str]]) -> Status:
    return classify(CANDIDATE, Outcomes(before=before, after=after)).status


def test_accepts_only_tests_that_flip_every_run() -> None:
    before = [{"keep": P, "flip": F, "wobble": F, "skip": S}] * 2
    before.append({"keep": P, "flip": F, "wobble": P, "skip": S})
    after = [{"keep": P, "flip": P, "wobble": P, "new": P, "skip": S}] * 3
    result = classify(CANDIDATE, Outcomes(before=before, after=after))
    assert result.status is Status.ACCEPTED
    assert result.fail_to_pass == ("flip", "new")
    assert result.pass_to_pass == ("keep",)


def test_rejections() -> None:
    passing, failing = [{"t": P}] * 3, [{"t": F}] * 3
    assert _classify(passing, passing) is Status.NOTHING_FLIPS
    assert _classify(failing, [{"t": P}, {"t": F}, {"t": P}]) is Status.FAILS_AFTER
    assert _classify([{}, {"t": F}, {"t": F}], passing) is Status.NO_OUTCOMES
    assert _classify(failing, passing[:2]) is Status.NO_OUTCOMES


def test_task_files_keep_the_hidden_tests_in_an_offline_verifier() -> None:
    result = classify(CANDIDATE, Outcomes(before=[{"t": F}] * 3, after=[{"t": P}] * 3))
    patches = {"solution": "s", "tests": "t"}
    files = task_files(result, "Fix x", "<!-- template -->\nBody", patches, lock_commit=BASE)
    assert files["instruction.md"] == "# Fix x\n\nBody\n"
    task = tomllib.loads(files["task.toml"])
    assert task["verifier"]["environment_mode"] == "separate"
    assert task["artifacts"] == [str(AGENT_DIFF)]
    assert "network_mode: none" in files["tests/docker-compose.yaml"]
    assert "damascus-box" in files["environment/docker-compose.yaml"]
    assert task["metadata"]["lock_commit"] == BASE
    # the hidden tests and the scorer go only to the verifier's image
    assert "COPY --from=damascus-scorer /score.py /tests/score.py" in files["tests/Dockerfile"]
    assert "tests/score.py" not in files
    assert Candidate.model_validate_json(CANDIDATE.model_dump_json()) == CANDIDATE
