import json

import pytest
from hypothesis import given, strategies as st
from pydantic import ValidationError

from damascus.contracts import (
    MAX_BOX_MINUTES,
    BoxResult,
    BoxStatus,
    Budget,
    Learning,
    Provenance,
    RecallPackage,
    TestReport,
    Ticket,
    WorkPackage,
)

text = st.text(min_size=1, max_size=50)
texts = st.lists(text, max_size=3).map(tuple)
pos = st.integers(min_value=1, max_value=10**9)
count = st.integers(min_value=0, max_value=10**9)

tickets = st.builds(
    Ticket,
    ticket_id=st.uuids(),
    spec_revision=pos,
    repo=st.from_regex(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", fullmatch=True),
    base_commit=st.from_regex(r"[0-9a-f]{40}", fullmatch=True),
    spec=text,
    acceptance_tests=texts,
    file_scope=texts,
)
budgets = st.builds(
    Budget,
    max_turns=pos,
    max_tokens=pos,
    max_minutes=st.integers(min_value=1, max_value=MAX_BOX_MINUTES),
)
learnings = st.builds(
    Learning, learning_id=text, text=text, provenance=st.sampled_from(Provenance)
)
recalls = st.builds(
    RecallPackage,
    release_id=st.none() | text,
    learnings=st.lists(learnings, max_size=3).map(tuple),
)
work_packages = st.builds(WorkPackage, ticket=tickets, budget=budgets, recall=recalls)
box_results = st.builds(
    BoxResult,
    ticket_id=st.uuids(),
    spec_revision=pos,
    status=st.sampled_from(BoxStatus),
    patch=st.text(max_size=50),
    test_patch=st.text(max_size=50),
    tests=st.builds(TestReport, passed=count, failed=count, errors=count),
    turns_used=count,
    tokens_used=count,
)


@given(work_packages)
def test_work_package_round_trips(wp: WorkPackage) -> None:
    assert WorkPackage.model_validate_json(wp.model_dump_json()) == wp


@given(box_results)
def test_box_result_round_trips(result: BoxResult) -> None:
    assert BoxResult.model_validate_json(result.model_dump_json()) == result


@given(work_packages)
def test_frozen_and_closed(wp: WorkPackage) -> None:
    with pytest.raises(ValidationError):
        wp.budget = wp.budget  # frozen
    with pytest.raises(ValidationError, match="extra_forbidden"):
        WorkPackage.model_validate_json(
            json.dumps({**wp.model_dump(mode="json"), "github_token": "x"})
        )


@pytest.mark.parametrize("provenance", ["TRUSTED", "HUMAN"])
def test_trusted_learning_accepted(provenance: str) -> None:
    payload = {"learning_id": "a", "text": "b", "provenance": provenance}
    assert Learning.model_validate_json(json.dumps(payload)).provenance == provenance


def test_untrusted_learning_rejected() -> None:
    payload = {"learning_id": "a", "text": "b", "provenance": "UNTRUSTED"}
    with pytest.raises(ValidationError, match="provenance"):
        Learning.model_validate_json(json.dumps(payload))


def test_long_box_rejected() -> None:
    with pytest.raises(ValidationError, match="max_minutes"):
        Budget(max_turns=1, max_tokens=1, max_minutes=MAX_BOX_MINUTES + 1)


def test_json_schema_generates() -> None:
    assert set(WorkPackage.model_json_schema()["properties"]) == {
        "ticket",
        "budget",
        "recall",
        "send_backs",
    }
