"""Compare two Harbor job directories task by task, with a bootstrap interval on the lift.

A trial is read from `<job>/<trial>/result.json`. One that Harbor did not score is dropped from
both arms: no reward, `reward_valid: false` or a recorded exception, as when a run
errors or its budget stops it. So only tasks scored in both arms are paired. The lift is the mean
of (second arm solved) minus (first arm solved) over those pairs. The report promotes the second
arm only when the 95% percentile interval on that mean is above zero and its cost per solved
task is no higher than the first arm's. Cost is in dollars when every run reports a price, and
in tokens otherwise (a local model has no price); a figure a run did not report is unknown,
not zero.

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
    cost: float | None  # dollars; None when any model's price is unknown, as for a local model
    tokens: int | None  # input and output tokens, None when not reported


class Report(NamedTuple):
    pairs: int
    lift: float
    low: float
    high: float
    minimum_detectable: float
    cost_per_solved_off: float | None
    cost_per_solved_on: float | None
    cost_basis: str  # "dollars", or "tokens" when a price is unknown in either arm
    promote: bool


class _Verifier(BaseModel):
    model_config = ConfigDict(frozen=True)
    rewards: dict[str, float] | None = None


class _Usage(BaseModel):
    model_config = ConfigDict(frozen=True)
    cost_usd: float | None = None


class _AgentResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    cost_usd: float | None = None
    n_input_tokens: int | None = None
    n_output_tokens: int | None = None
    model_usage: dict[str, _Usage] | None = None  # Harbor writes null before a trajectory


class _Step(BaseModel):
    model_config = ConfigDict(frozen=True)
    exception_info: object | None = None


class _TrialResult(BaseModel):
    """The parts of Harbor's trial result.json this report reads."""

    model_config = ConfigDict(frozen=True)
    task_name: str
    reward_valid: bool = True
    exception_info: object | None = None
    step_results: list[_Step] | None = None  # multi-step tasks record exceptions here
    verifier_result: _Verifier | None = None
    agent_result: _AgentResult | None = None


def read_job(job: Path) -> dict[str, Trial]:
    """Scored trials in a job directory, by task name."""
    trials: dict[str, Trial] = {}
    for path in sorted(job.glob("*/result.json")):
        result = _TrialResult.model_validate_json(path.read_text())
        steps = result.step_results or []
        rewards = result.verifier_result.rewards if result.verifier_result else None
        if (
            not rewards
            or "reward" not in rewards
            or not result.reward_valid
            or result.exception_info
            or any(step.exception_info for step in steps)
        ):
            continue
        agent = result.agent_result or _AgentResult()
        # Harbor writes 0.0 at the top when the per-model prices are unknown, so read those
        # and a null there means no model was seen, so the total says nothing
        if agent.model_usage is None:
            prices = [None]
        else:
            prices = [u.cost_usd for u in agent.model_usage.values()] or [agent.cost_usd]
        cost = None if None in prices else sum(p for p in prices if p is not None)
        tokens = None
        if agent.n_input_tokens is not None and agent.n_output_tokens is not None:
            tokens = agent.n_input_tokens + agent.n_output_tokens
        trials[result.task_name] = Trial(rewards["reward"] >= 1.0, cost, tokens)
    return trials


def _per_solved(spend: list[float | int | None], solved: int) -> float | None:
    """Total spend over solved tasks; None if nothing was solved or a figure is missing."""
    if not solved or None in spend:
        return None
    return sum(x for x in spend if x is not None) / solved


def compare(off: dict[str, Trial], on: dict[str, Trial]) -> Report:
    tasks = sorted(off.keys() & on.keys())
    if not tasks:
        return Report(0, 0.0, 0.0, 0.0, math.inf, None, None, "dollars", False)
    off_trials = [off[t] for t in tasks]
    on_trials = [on[t] for t in tasks]
    diffs = [int(b.solved) - int(a.solved) for a, b in zip(off_trials, on_trials, strict=True)]
    rng = random.Random(0)  # fixed, so a report can be reproduced
    means = sorted(sum(rng.choices(diffs, k=len(diffs))) / len(diffs) for _ in range(RESAMPLES))
    low, high = means[int(0.025 * RESAMPLES)], means[int(0.975 * RESAMPLES) - 1]
    dollars = all(t.cost is not None for t in off_trials + on_trials)
    spend_off = [t.cost if dollars else t.tokens for t in off_trials]
    spend_on = [t.cost if dollars else t.tokens for t in on_trials]
    cost_off = _per_solved(spend_off, sum(t.solved for t in off_trials))
    cost_on = _per_solved(spend_on, sum(t.solved for t in on_trials))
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
        cost_basis="dollars" if dollars else "tokens",
        promote=low > 0 and no_dearer,
    )


def main(argv: list[str]) -> None:
    off, on = (read_job(Path(a)) for a in argv)
    report = compare(off, on)
    print(f"paired tasks: {report.pairs} (scored: {len(off)} first arm, {len(on)} second)")
    print(f"lift: {report.lift:+.3f}, 95% interval [{report.low:+.3f}, {report.high:+.3f}]")
    print(f"smallest lift this many tasks can detect: about {report.minimum_detectable:.3f}")
    print(
        f"{report.cost_basis} per solved task: "
        f"{report.cost_per_solved_off} -> {report.cost_per_solved_on}"
    )
    print(f"promote: {report.promote}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python -m damascus.paired FIRST_ARM_JOB SECOND_ARM_JOB")
    main(sys.argv[1:])
