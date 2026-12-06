"""Run mini-swe-agent on the eval set through Inspect, with or without the memory file.

    uv run inspect eval src/damascus/evals.py --model openai/qwen3.6:latest \\
        -T memory=true -T limit=5

Model calls go from the sandbox to Inspect over the sandbox bridge, then from Inspect to the
relay's LiteLLM on 127.0.0.1:4000 (OPENAI_BASE_URL, OPENAI_API_KEY). The sandbox has no
network. The memory file reaches the agent as system instructions ahead of the task. Runs are
capped by tokens and messages, not by wall clock.
"""

import asyncio
import re
import subprocess
from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import Score, Target, accuracy, scorer, stderr
from inspect_ai.solver import TaskState
from inspect_ai.util import sandbox
from inspect_swe import mini_swe_agent

from damascus import scoring
from damascus.evalset import ROOT, TASKS

MEMORY = ROOT / "evals" / "memory" / "openai-agents-python.md"
COMPOSE = ROOT / "data" / "compose"

_SERVICE = """services:
  default:
    image: {image}
    init: true
    command: tail -f /dev/null
    working_dir: /repo
    network_mode: none
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    tmpfs: ["/tmp:exec"]
    mem_limit: 4g
    cpus: 2
    pids_limit: 512
"""


def _meta(folder: Path, key: str) -> str:
    found = re.search(rf'^{key} = "([^"]+)"', (folder / "task.toml").read_text(), re.MULTILINE)
    assert found, f"{folder}: no {key}"
    return found[1]


def build_image(folder: Path) -> str:
    """Build the task's image unless it exists; returns its name."""
    image = _meta(folder, "docker_image")
    present = subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, check=False
    )
    if present.returncode != 0:
        base = _meta(folder, "base_commit")
        subprocess.run(
            ["docker", "build", "-q", "--target", "task", "--build-arg", f"LOCK_AT={base}"]
            + ["--build-arg", f"BASE_COMMIT={base}", "-t", image, str(ROOT)],
            capture_output=True,
            check=True,
        )
    return image


def samples(limit: int | None) -> list[Sample]:
    # oldest first, so a small limit takes the same tasks every time
    folders = sorted(TASKS.iterdir(), key=lambda f: _meta(f, "merged_at"))[:limit]
    COMPOSE.mkdir(parents=True, exist_ok=True)
    out: list[Sample] = []
    for folder in folders:
        image = build_image(folder)
        compose = COMPOSE / f"{folder.name}.yaml"
        compose.write_text(_SERVICE.format(image=image))
        out.append(
            Sample(
                id=folder.name,
                input=(folder / "instruction.md").read_text(),
                metadata={"folder": str(folder), "image": image},
                sandbox=("docker", str(compose)),
            )
        )
    return out


@scorer(metrics=[accuracy(), stderr()])
def patch_scorer():
    async def score(state: TaskState, target: Target) -> Score:
        _ = target
        diff = await sandbox().exec(list(scoring.DIFF_COMMAND))
        result = await asyncio.to_thread(
            scoring.score,
            Path(state.metadata["folder"]),
            state.metadata["image"],
            diff.stdout,
        )
        return Score(value=1 if result.solved else 0, metadata=result.model_dump())

    return score


@task
def memory_ab(memory: bool = False, limit: int | None = None) -> Task:
    return Task(
        dataset=samples(limit),
        solver=mini_swe_agent(
            system_prompt=MEMORY.read_text() if memory else None,
            cwd="/repo",
            version="sandbox",
            # mini-swe-agent cannot price the bridged model; Inspect records tokens itself
            env={"MSWEA_COST_TRACKING": "ignore_errors", "LITELLM_LOCAL_MODEL_COST_MAP": "True"},
        ),
        scorer=patch_scorer(),
        token_limit=2_000_000,
        message_limit=300,
    )
