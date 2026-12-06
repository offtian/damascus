"""Box start limits, checked with fakes so no Docker or relay is needed."""

import json
import subprocess
from datetime import date
from typing import Any

import pytest

from damascus import boxes, relay

LOCAL = "qwen3.6:latest"
HOSTED = "claude-sonnet-5-5"


class Fakes:
    """Stands in for Docker and the relay; records the budget each key was minted with."""

    def __init__(self, running: int = 0, spent: float = 0.0) -> None:
        self.running = running
        self.spent = spent
        self.budgets: list[float] = []
        self.commands: list[list[str]] = []

    def run(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.commands.append(cmd)
        out = "box\n" * self.running if cmd[:2] == ["docker", "ps"] else "id\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def mint(self, seconds: int, budget: float, models: Any, alias: str | None = None) -> str:
        self.budgets.append(budget)
        return "key"


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    f = Fakes()
    monkeypatch.setattr(boxes.subprocess, "run", f.run)
    monkeypatch.setattr(boxes, "mint_key", f.mint)
    monkeypatch.setattr(boxes, "month_spend", lambda: f.spent)
    return f


def test_local_box_is_refused_when_every_slot_is_busy(fakes: Fakes) -> None:
    fakes.running = boxes.MAX_LOCAL_BOXES
    with pytest.raises(boxes.NoFreeSlot):
        boxes.start("a", "img", ["x"], [LOCAL])
    assert not any(c[:2] == ["docker", "run"] for c in fakes.commands)


def test_local_box_starts_in_a_free_slot_and_is_labelled(fakes: Fakes) -> None:
    fakes.running = boxes.MAX_LOCAL_BOXES - 1
    boxes.start("a", "img", ["x"], [LOCAL])
    run = next(c for c in fakes.commands if c[:2] == ["docker", "run"])
    assert f"--label={boxes.LOCAL_LABEL}=1" in run


def test_hosted_box_ignores_slots_and_is_not_labelled(fakes: Fakes) -> None:
    fakes.running = boxes.MAX_LOCAL_BOXES
    boxes.start("a", "img", ["x"], [HOSTED])
    run = next(c for c in fakes.commands if c[:2] == ["docker", "run"])
    assert f"--label={boxes.LOCAL_LABEL}=1" not in run


def test_hosted_box_is_refused_once_the_month_is_spent(fakes: Fakes) -> None:
    fakes.spent = boxes.MONTHLY_BUDGET_USD
    with pytest.raises(boxes.BudgetExhausted):
        boxes.start("a", "img", ["x"], [HOSTED])
    assert fakes.budgets == []  # no key was minted


def test_hosted_key_is_capped_at_what_is_left(fakes: Fakes) -> None:
    fakes.spent = boxes.MONTHLY_BUDGET_USD - 0.25
    boxes.start("a", "img", ["x"], [HOSTED], budget_usd=1.0)
    assert fakes.budgets == [0.25]


def test_local_box_still_runs_after_the_hosted_budget_is_spent(fakes: Fakes) -> None:
    fakes.spent = boxes.MONTHLY_BUDGET_USD + 5
    boxes.start("a", "img", ["x"], [LOCAL])
    assert fakes.budgets == [1.0]


def test_month_spend_sums_the_days_of_this_month(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def admin(path: str, body: object, url: str) -> Any:
        asked.append(path)
        return json.loads('[{"date": "2026-12-05", "spend": 0.08}, {"date": "x", "spend": 1.5}]')

    monkeypatch.setattr(relay, "_admin", admin)
    assert relay.month_spend(date(2026, 12, 6)) == pytest.approx(1.58)
    assert "start_date=2026-12-01&end_date=2026-12-07" in asked[0]
