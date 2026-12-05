import inspect
from itertools import product

from hypothesis import given
from hypothesis import strategies as st

from damascus.gate import DECISION_TABLE, Decision, TestOutcome, Verdict, gate

ALL = list(product((True, False), Verdict, TestOutcome))


def test_table_is_total() -> None:
    """Every one of the 18 combinations matches a row, so gate() never needs its fallback."""
    for protected, review, tests in ALL:
        assert any(
            p in (None, protected) and v in (None, review) and t in (None, tests)
            for p, v, t, _ in DECISION_TABLE
        ), (protected, review, tests)


def test_every_row_is_reachable() -> None:
    decided = [gate(protected_path_touched=p, review=r, gate_tests=t) for p, r, t in ALL]
    assert set(decided) == set(Decision)
    assert decided.count(Decision.PASS) == 1


@given(st.booleans(), st.sampled_from(Verdict), st.sampled_from(TestOutcome))
def test_gate_properties(protected: bool, review: Verdict, tests: TestOutcome) -> None:
    decision = gate(protected_path_touched=protected, review=review, gate_tests=tests)
    passing = not protected and review is Verdict.APPROVE and tests is TestOutcome.PASS
    assert (decision is Decision.PASS) == passing
    if protected or review is Verdict.ABORT or tests is TestOutcome.ERROR:
        assert decision is Decision.ABORT
    elif not passing:
        assert decision is Decision.SEND_BACK


def test_no_string_input_reaches_gate() -> None:
    hints = inspect.get_annotations(gate)
    assert str not in hints.values()
    assert hints == {
        "protected_path_touched": bool,
        "review": Verdict,
        "gate_tests": TestOutcome,
        "return": Decision,
    }
