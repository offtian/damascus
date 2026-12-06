import json
from collections.abc import Mapping
from pathlib import Path

from damascus.paired import compare, read_job


def _job(
    root: Path,
    name: str,
    trials: Mapping[str, float | None],
    cost: float | None = 0.0,
    tokens: int | None = 1000,
    priced: bool = True,
    invalid: tuple[str, ...] = (),
) -> Path:
    job = root / name
    job.mkdir(parents=True)
    for task, reward in trials.items():
        trial = job / f"{task}__abc"
        trial.mkdir(parents=True)
        result: dict[str, object] = {
            "task_name": f"damascus/{task}",
            "agent_result": {
                "cost_usd": cost,
                "n_input_tokens": tokens,
                "n_output_tokens": tokens,
                # Harbor writes 0.0 on top and null here when a model has no price
                "model_usage": {"m": {"cost_usd": cost if priced else None}},
            },
            "reward_valid": task not in invalid,
            "exception_info": None if task not in invalid else {"exception_type": "Stopped"},
            "verifier_result": None if reward is None else {"rewards": {"reward": reward}},
        }
        (trial / "result.json").write_text(json.dumps(result))
    (job / "result.json").write_text("{}")  # the job's own summary is not a trial
    return job


def _ids(n: int) -> list[str]:
    return [f"t{i}" for i in range(n)]


def test_read_job_keeps_scored_trials_only(tmp_path: Path) -> None:
    job = _job(tmp_path, "a", {"t1": 1.0, "t2": 0.0, "t3": None})
    assert {t: r.solved for t, r in read_job(job).items()} == {
        "damascus/t1": True,
        "damascus/t2": False,
    }


def test_a_clear_lift_is_promoted(tmp_path: Path) -> None:
    ids = _ids(40)
    off = _job(tmp_path, "off", dict.fromkeys(ids, 0.0))
    on = _job(tmp_path, "on", {t: float(i < 20) for i, t in enumerate(ids)})
    report = compare(read_job(off), read_job(on))
    assert report.pairs == 40
    assert report.lift == 0.5
    assert report.low > 0
    assert report.promote


def test_no_change_is_not_promoted(tmp_path: Path) -> None:
    same = {t: float(i % 2) for i, t in enumerate(_ids(40))}
    report = compare(read_job(_job(tmp_path, "off", same)), read_job(_job(tmp_path, "on", same)))
    assert report.lift == 0
    assert report.low <= 0 <= report.high
    assert not report.promote


def test_only_tasks_scored_in_both_arms_are_paired(tmp_path: Path) -> None:
    off = _job(tmp_path, "off", {"t1": 0.0, "t2": 0.0, "t3": None})
    on = _job(tmp_path, "on", {"t1": 1.0, "t3": 1.0, "t4": 1.0})
    assert compare(read_job(off), read_job(on)).pairs == 1


def test_a_dearer_arm_is_not_promoted_even_with_a_lift(tmp_path: Path) -> None:
    ids = _ids(40)
    off = _job(tmp_path, "off", {t: float(i < 5) for i, t in enumerate(ids)}, cost=0.1)
    on = _job(tmp_path, "on", {t: float(i < 25) for i, t in enumerate(ids)}, cost=1.0)
    report = compare(read_job(off), read_job(on))
    assert report.low > 0
    assert not report.promote


def test_the_same_inputs_give_the_same_interval(tmp_path: Path) -> None:
    ids = _ids(30)
    off = read_job(_job(tmp_path, "off", {t: float(i % 3 == 0) for i, t in enumerate(ids)}))
    on = read_job(_job(tmp_path, "on", {t: float(i % 2 == 0) for i, t in enumerate(ids)}))
    assert compare(off, on) == compare(off, on)


def test_no_pairs_is_not_promoted(tmp_path: Path) -> None:
    report = compare(read_job(_job(tmp_path, "off", {})), read_job(_job(tmp_path, "on", {})))
    assert report.pairs == 0
    assert not report.promote


def test_a_trial_harbor_marks_invalid_is_dropped_from_both_arms(tmp_path: Path) -> None:
    ids = _ids(20)
    off = _job(tmp_path, "off", dict.fromkeys(ids, 0.0), invalid=tuple(ids[:10]))
    on = _job(tmp_path, "on", {t: float(i < 10) for i, t in enumerate(ids)})
    assert len(read_job(off)) == 10
    report = compare(read_job(off), read_job(on))
    assert report.pairs == 10
    assert report.lift == 0


def test_the_smallest_detectable_lift_depends_on_the_task_count_alone(tmp_path: Path) -> None:
    same = dict.fromkeys(_ids(18), 0.0)
    report = compare(read_job(_job(tmp_path, "off", same)), read_job(_job(tmp_path, "on", same)))
    assert 0.2 < report.minimum_detectable < 0.3
    one = compare({"t": read_job(_job(tmp_path, "a", {"t": 0.0}))["damascus/t"]}, {})
    assert one.minimum_detectable == float("inf")


def test_an_arm_with_no_cost_data_is_not_promoted(tmp_path: Path) -> None:
    ids = _ids(40)
    off = _job(tmp_path, "off", {t: float(i < 5) for i, t in enumerate(ids)}, cost=0.5)
    on = _job(tmp_path, "on", {t: float(i < 25) for i, t in enumerate(ids)}, None, tokens=None)
    report = compare(read_job(off), read_job(on))
    assert report.low > 0
    assert report.cost_per_solved_on is None
    assert not report.promote


def test_a_model_with_no_price_is_compared_in_tokens(tmp_path: Path) -> None:
    ids = _ids(40)
    off = {t: float(i < 5) for i, t in enumerate(ids)}
    on = {t: float(i < 25) for i, t in enumerate(ids)}
    cheaper = compare(
        read_job(_job(tmp_path, "a", off, tokens=2000, priced=False)),
        read_job(_job(tmp_path, "b", on, tokens=1000, priced=False)),
    )
    assert cheaper.cost_basis == "tokens"
    assert cheaper.promote
    dearer = compare(
        read_job(_job(tmp_path, "c", off, tokens=1000, priced=False)),
        read_job(_job(tmp_path, "d", on, tokens=10000, priced=False)),
    )
    assert dearer.low > 0
    assert not dearer.promote


def test_a_trial_with_no_model_usage_does_not_stop_the_report(tmp_path: Path) -> None:
    ids = _ids(20)
    off = _job(tmp_path, "off", {t: float(i < 5) for i, t in enumerate(ids)})
    on = _job(tmp_path, "on", {t: float(i < 15) for i, t in enumerate(ids)})
    for trial in (tmp_path / "on").glob("t0__*/result.json"):
        data = json.loads(trial.read_text())
        data["agent_result"]["model_usage"] = None  # Harbor writes this before a trajectory
        trial.write_text(json.dumps(data))
    kept = read_job(on)
    assert kept["damascus/t0"].cost is None
    assert compare(read_job(off), kept).cost_basis == "tokens"


def _edit_trial(job: Path, task: str, **changes: object) -> None:
    for path in job.glob(f"{task}__*/result.json"):
        path.write_text(json.dumps(json.loads(path.read_text()) | changes))


def test_a_trial_without_a_usable_reward_or_with_a_step_exception_is_dropped(
    tmp_path: Path,
) -> None:
    job = _job(tmp_path, "a", dict.fromkeys(_ids(5), 1.0))
    _edit_trial(job, "t0", verifier_result={"rewards": None})
    _edit_trial(job, "t1", verifier_result={"rewards": {"pass": 1.0}})
    _edit_trial(job, "t2", step_results=[{"exception_info": {"exception_type": "Timeout"}}])
    _edit_trial(job, "t3", step_results=[{"exception_info": None}])
    assert set(read_job(job)) == {"damascus/t3", "damascus/t4"}
