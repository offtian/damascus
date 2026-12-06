import os
import subprocess

import pytest

from damascus import images

REPO = "offtian/damascus"
COMMIT = "496ae613180609dd756de2201b922fd9ce267db4"


def test_image_name_is_per_repo_and_commit() -> None:
    assert images.image_name("Owner/Repo", COMMIT) == "damascus-box-owner-repo:496ae6131806"


def test_only_passed_tests_are_counted() -> None:
    output = (
        "PASSED tests/test_a.py::test_one\n"
        "SKIPPED [1] tests/test_b.py:3: not here\n"
        "FAILED tests/test_c.py::test_two - assert 1 == 2\n"
        "PASSED tests/test_a.py::test_three[x-1]\n"
        "PASSED tests/test_a.py::test_four[a b]\n"
    )
    assert images.passed_ids(output) == {
        "tests/test_a.py::test_one",
        "tests/test_a.py::test_three[x-1]",
        "tests/test_a.py::test_four[a b]",
    }


@pytest.mark.skipif(
    not os.environ.get("GITHUB_TOKEN"),
    reason="builds from the private repo: GITHUB_TOKEN=$(gh auth token) uv run pytest",
)
def test_image_runs_offline_with_the_same_results_and_holds_no_token() -> None:
    token = os.environ["GITHUB_TOKEN"]
    image = images.build(REPO, COMMIT, token)
    before = images.baseline_passed(image)
    assert before  # the suite ran, and passed, at build
    assert images.offline_passed(image) == before
    history = subprocess.run(
        ["docker", "history", "--no-trunc", image], capture_output=True, text=True, check=True
    ).stdout
    assert token not in history
