"""Compare two Harbor job directories task by task, with a bootstrap interval on the lift.

A trial is read from `<job>/<trial>/result.json`. One that Harbor did not score is dropped from
both arms: no verifier result, `reward_valid: false` or a recorded exception, as when a run
errors or its budget stops it. So only tasks scored in both arms are paired. The lift is the mean
of (second arm solved) minus (first arm solved) over those pairs. The report promotes the second
arm only when the 95% percentile interval on that mean is above zero and its cost per solved
task is no higher than the first arm's; a cost the run did not report counts as unknown, not
zero.

    uv run python -m damascus.paired data/jobs/memory-off data/jobs/memory-on
"""

import math
import random
import sys
from pathlib import Path
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict

RESAMPLES = 10_000
Z_ALPHA_PLUS_BETA = 2.8  # 5% two-sided significance and 80% power
# Spread of one task's paired difference (solved in only one arm counts +1 or -1), taken as 12%
# of tasks flipping. It depends on the memory file, not on the sample, so the smallest lift the
# task count can detect is stated before the arms are compared: about 0.10 on 100 tasks.
ASSUMED_SPREAD = 0.35


class Trial(NamedTuple):
    solved: bool
    cost: float | None  # None when the run did not report one


class Report(NamedTuple):
    pairs: int
    lift: float
    low: float
    high: float
    minimum_detectable: float
    cost_per_solved_off: float | None
    cost_per_solved_on: float | None
    promote: bool


class _Verifier(BaseModel):
    model_config = ConfigDict(frozen=True)
    rewards: dict[str, float]


class _AgentResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    cost_usd: float | None = None


class _TrialResult(BaseModel):
    """The parts of Harbor's trial result.json this report reads."""

    model_config = ConfigDict(frozen=True)
    task_name: str
    reward_valid: bool = True
    exception_info: object | None = None
    verifier_result: _Verifier | None = None
    agent_result: _AgentResult | None = None


def read_job(job: Path) -> dict[str, Trial]:
    """Scored trials in a job directory, by task name."""
    trials: dict[str, Trial] = {}
    for path in sorted(job.glob("*/result.json")):
        result = _TrialResult.model_validate_json(path.read_text())
        if result.verifier_result is None or not result.reward_valid or result.exception_info:
            continue
        cost = result.agent_result.cost_usd if result.agent_result else None
        reward = result.verifier_result.rewards["reward"]
        trials[result.task_name] = Trial(reward >= 1.0, cost)
    return trials


def _cost_per_solved(trials: list[Trial]) -> float | None:
    """Total cost over solved tasks; None if nothing was solved or a cost is unknown."""
    solved = sum(t.solved for t in trials)
    costs = [t.cost for t in trials]
    if not solved or None in costs:
        return None
    return sum(c for c in costs if c is not None) / solved


def compare(off: dict[str, Trial], on: dict[str, Trial]) -> Report:
    tasks = sorted(off.keys() & on.keys())
    if not tasks:
        return Report(0, 0.0, 0.0, 0.0, math.inf, None, None, False)
    off_trials = [off[t] for t in tasks]
    on_trials = [on[t] for t in tasks]
    diffs = [int(b.solved) - int(a.solved) for a, b in zip(off_trials, on_trials, strict=True)]
    rng = random.Random(0)  # fixed, so a report can be reproduced
    means = sorted(sum(rng.choices(diffs, k=len(diffs))) / len(diffs) for _ in range(RESAMPLES))
    low, high = means[int(0.025 * RESAMPLES)], means[int(0.975 * RESAMPLES) - 1]
    cost_off, cost_on = _cost_per_solved(off_trials), _cost_per_solved(on_trials)
    # a first arm that solved nothing leaves nothing to be dearer than; otherwise an unknown
    # cost on either side cannot show the second arm is no dearer
    no_dearer = not any(t.solved for t in off_trials) or (
        cost_off is not None and cost_on is not None and cost_on <= cost_off
    )
    return Report(
        pairs=len(tasks),
        lift=sum(diffs) / len(diffs),
        low=low,
        high=high,
        minimum_detectable=Z_ALPHA_PLUS_BETA * ASSUMED_SPREAD / math.sqrt(len(diffs)),
        cost_per_solved_off=cost_off,
        cost_per_solved_on=cost_on,
        promote=low > 0 and no_dearer,
    )


def main(argv: list[str]) -> None:
    off, on = (read_job(Path(a)) for a in argv)
    report = compare(off, on)
    print(f"paired tasks: {report.pairs} (scored: {len(off)} first arm, {len(on)} second)")
    print(f"lift: {report.lift:+.3f}, 95% interval [{report.low:+.3f}, {report.high:+.3f}]")
    print(f"smallest lift this many tasks can detect: about {report.minimum_detectable:.3f}")
    print(f"cost per solved task: {report.cost_per_solved_off} -> {report.cost_per_solved_on}")
    print(f"promote: {report.promote}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python -m damascus.paired FIRST_ARM_JOB SECOND_ARM_JOB")
    main(sys.argv[1:])
