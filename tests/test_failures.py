import json
from pathlib import Path

from hypothesis import given, strategies as st
from pydantic import BaseModel, ConfigDict, Field

from damascus.failures import FailureClass, classify


class Sample(BaseModel):
    """One failed tool call, labelled by hand: what it exited with, printed and was."""

    model_config = ConfigDict(frozen=True, populate_by_name=True)
    exit: int
    output: str
    kind: FailureClass = Field(alias="class")


# Outputs shaped like what pytest, ruff, pyright, pip, uv, git, curl and Python print in a box
# with no network and a read-only root. An exit code of -1 with no output is a call that was
# killed when its time ran out.
SAMPLES = [
    Sample.model_validate(raw)
    for raw in json.loads((Path(__file__).parent / "failure_samples.json").read_text())
]


def timed_out(sample: Sample) -> bool:
    return sample.exit == -1


def test_there_are_at_least_fifty_samples() -> None:
    assert len(SAMPLES) >= 50


def test_every_class_but_other_has_samples() -> None:
    assert {s.kind for s in SAMPLES} == set(FailureClass) - {FailureClass.OTHER}


def test_every_sample_is_labelled_correctly() -> None:
    """The plan asks for nine in ten; the set has grown by the failures a review found."""
    wrong = [
        (s.output, s.kind, got)
        for s in SAMPLES
        if (got := classify(s.output, s.exit, timed_out=timed_out(s))) is not s.kind
    ]
    assert not wrong


def test_a_dependency_install_that_cannot_reach_the_network_is_not_a_missing_package() -> None:
    output = (
        "ERROR: Could not find a version that satisfies the requirement x\n"
        "ERROR: No matching distribution found for x\n"
        "NewConnectionError: Temporary failure in name resolution"
    )
    assert classify(output, 1) is FailureClass.NETWORK_BLOCKED


def test_a_timeout_with_no_output_is_a_timeout() -> None:
    assert classify("", None, timed_out=True) is FailureClass.TIMEOUT


def test_a_timeout_that_was_waiting_on_the_network_is_network_blocked() -> None:
    output = "Retrying ... Network is unreachable"
    assert classify(output, None, timed_out=True) is FailureClass.NETWORK_BLOCKED


def test_success_is_not_a_failure_whatever_the_output_says() -> None:
    assert classify("FAILED looks bad but exit was 0", 0) is None


def test_an_unrecognised_failure_is_other() -> None:
    assert classify("something odd happened", 3) is FailureClass.OTHER
    assert classify("", None) is FailureClass.OTHER


@given(st.text(), st.one_of(st.none(), st.integers(-300, 300)), st.booleans())
def test_every_input_gets_a_class_and_zero_means_success(
    output: str, exit_code: int | None, time_out: bool
) -> None:
    got = classify(output, exit_code, timed_out=time_out)
    assert (got is None) == (exit_code == 0 and not time_out)
